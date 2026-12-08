"""分诊节点。

失败路径先于成功路径设计，顺序是：
  模型调用（8 秒超时）
    → JSON 解析
      → Schema 校验
        → 一次修复重试（把校验错误回灌）
          → 规则兜底
            → 标记 needs_human（最差也不丢单）

任何一步失败都不会让任务消失，只会改变 decision_path 和是否转人工。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import audit, rules
from .db import tx
from .providers import Provider, ProviderError

PROMPT_VER = "v1"
# 超时值取决于后端：本地 7B 首 token 常在 3 秒内，云端带 JSON 约束的生成需要 10 到 20 秒。
# 写成可配置项，避免切换后端时被硬编码值误伤。
MODEL_TIMEOUT = float(os.getenv("TRIAGE_TIMEOUT", "25"))
CONFIDENCE_THRESHOLD = 0.7

# 优先级是业务规则，不是语义判断：由 type 派生即可，模型只在能识别
# 明确紧急信号（如「下周一必须到货」）时才允许覆盖。
PRIORITY_BY_TYPE = {
    "complaint": "p1",
    "inquiry": "p2",
    "chase": "p2",
    "after_sales": "p2",
    "spam": "p3",
    "unknown": "p3",
}


def resolve_priority(result: TriageResult) -> TriageResult:
    """模型未给出合法优先级时按 type 兜底，保证落库字段永远可排序。"""
    if result.priority not in {"p1", "p2", "p3"}:
        result.priority = PRIORITY_BY_TYPE.get(result.type, "p3")
    return result

SYSTEM_PROMPT = """你是外贸制造企业的询价邮件分诊员。只输出 JSON，不要任何解释文字。

字段定义：
- type: inquiry(询价/报价请求) | chase(催单/追问进度) | complaint(投诉/索赔/质量异议) | after_sales(售后/维修/备件/安装) | spam(推广/垃圾) | unknown(无法判断)
- priority: p1(24小时内可能丢单或涉赔) | p2(3个工作日内) | p3(可延后)。spam 与 unknown 一律填 p3，不存在「无优先级」
- confidence: 0 到 1 的小数，表示你对 type 判断的把握
- product: 客户询问的产品名称，原文抽取；没有则 null
- quantity: 采购数量，只填数字；没有则 null
- delivery_date: 期望交期，格式 YYYY-MM-DD；只有月份填该月 1 日；没有则 null
- country: 目的国 ISO 3166-1 两位代码；没有则 null

判断原则：
- 只要出现索赔、破损、质量异议，即便同时提到订单，也归 complaint。
- 只追问已下单进度、未收到回复的，归 chase，不要归 inquiry。
- 明显是推销服务、SEO、加密币的，归 spam。
- 信息不足以判断时填 unknown，不要猜。"""

USER_TEMPLATE = """发件人: {mail_from}
主题: {subject}

正文:
{body}"""


class TriageResult(BaseModel):
    type: str
    priority: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    product: str | None = None
    quantity: int | None = None
    delivery_date: str | None = None
    country: str | None = None

    @field_validator("type")
    @classmethod
    def _type_allowed(cls, v: str) -> str:
        allowed = {"inquiry", "chase", "complaint", "after_sales", "spam", "unknown"}
        if v not in allowed:
            raise ValueError(f"type 必须是 {sorted(allowed)} 之一")
        return v

    @field_validator("priority")
    @classmethod
    def _priority_allowed(cls, v: str | None) -> str | None:
        # 允许缺失：优先级本质是 type 的派生值，模型填不出来时由
        # PRIORITY_BY_TYPE 兜底，而不是把整条工单判为非法。
        if v in (None, "", "unknown", "null"):
            return None
        if v not in {"p1", "p2", "p3"}:
            raise ValueError("priority 必须是 p1 / p2 / p3")
        return v

    @field_validator("delivery_date")
    @classmethod
    def _date_format(cls, v: str | None) -> str | None:
        if v is None:
            return None
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError("delivery_date 必须是 YYYY-MM-DD")
        return v


@dataclass
class Outcome:
    ticket_id: int
    type: str
    priority: str
    confidence: float
    needs_human: bool
    decision_path: str
    latency_ms: int
    tokens: int


def extract_json(text: str) -> dict[str, Any]:
    """模型偶尔会包 ```json 或加前后缀，这里做一次宽松提取。"""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z]*\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    start, end = stripped.find("{"), stripped.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("响应中找不到 JSON 对象")
    return json.loads(stripped[start : end + 1])


async def _call_model(provider: Provider, mail_from: str, subject: str, body: str, key: str) -> tuple[TriageResult, int, str]:
    user = USER_TEMPLATE.format(mail_from=mail_from, subject=subject, body=body[:6000])
    completion = await asyncio.wait_for(provider.complete(SYSTEM_PROMPT, user, key=key), timeout=MODEL_TIMEOUT)
    data = extract_json(completion.text)
    return TriageResult(**data), completion.tokens, completion.model


async def _call_with_repair(
    provider: Provider, mail_from: str, subject: str, body: str, key: str
) -> tuple[TriageResult, int, str, str]:
    """返回 (结果, tokens, 模型名, decision_path)。"""
    try:
        result, tokens, model = await _call_model(provider, mail_from, subject, body, key)
        return result, tokens, model, "model"
    except (ValidationError, ValueError, KeyError, TypeError) as first_error:
        # 修复重试：把错误原文回灌，让模型自己改。只重试一次，避免无限循环。
        repair_user = (
            USER_TEMPLATE.format(mail_from=mail_from, subject=subject, body=body[:6000])
            + f"\n\n上一次输出不合法：{str(first_error)[:400]}\n只输出修正后的 JSON。"
        )
        completion = await asyncio.wait_for(
            provider.complete(SYSTEM_PROMPT, repair_user, key=f"{key}#fix"), timeout=MODEL_TIMEOUT
        )
        data = extract_json(completion.text)
        result = TriageResult(**data)
        return result, completion.tokens, completion.model, "model_retry"


def _persist(
    conn: sqlite3.Connection,
    message_id: int,
    result: TriageResult,
    decision_path: str,
    model: str,
    latency_ms: int,
    tokens: int,
    needs_human: bool,
    prompt_ver: str = PROMPT_VER,
) -> int:
    cur = conn.execute(
        """INSERT INTO tickets(message_id, type, priority, sla_due, confidence, product, quantity,
                               delivery_date, country, needs_human, decision_path, model, prompt_ver,
                               latency_ms, tokens)
           VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            message_id,
            result.type,
            result.priority,
            result.confidence,
            result.product,
            result.quantity,
            result.delivery_date,
            result.country,
            1 if needs_human else 0,
            decision_path,
            model,
            prompt_ver,
            latency_ms,
            tokens,
        ),
    )
    return int(cur.lastrowid)


@dataclass
class Analysis:
    result: TriageResult
    decision_path: str
    tokens: int
    model: str
    latency_ms: int
    error: str | None = None
    # v2 专用：抽取到了内容但归一化层没覆盖的表达，用于定位规则缺口
    gaps: list[str] = field(default_factory=list)


async def triage_analyze(
    provider: Provider,
    mail_from: str,
    subject: str,
    body: str,
    *,
    content_key: str,
    strict: bool = False,
) -> Analysis:
    """纯函数版本：不写库，供评测与回归使用。

    strict=True 时不走规则降级，缺少录制文件直接抛错，
    避免评测把「回放缺失」静默算成「模型判错」。
    """
    started = time.perf_counter()
    try:
        result, tokens, model, decision_path = await _call_with_repair(
            provider, mail_from, subject, body, content_key
        )
        return Analysis(
            resolve_priority(result),
            decision_path,
            tokens,
            model,
            int((time.perf_counter() - started) * 1000),
        )

    except Exception as exc:  # noqa: BLE001
        if strict:
            raise

        rule_result = rules.classify(subject, body)
        priority = {"complaint": "p1", "chase": "p2", "inquiry": "p2"}.get(rule_result.type, "p3")
        result = TriageResult(
            type=rule_result.type,
            priority=priority,
            confidence=0.3,
            product=rule_result.product,
            quantity=rule_result.quantity,
            delivery_date=rule_result.delivery_date,
            country=rule_result.country,
        )
        return Analysis(
            result,
            "rules",
            0,
            provider.model,
            int((time.perf_counter() - started) * 1000),
            error=str(exc)[:400],
        )


def needs_human(result: TriageResult, gate: bool = True) -> bool:
    if result.type == "unknown":
        return True
    return bool(gate and result.confidence < CONFIDENCE_THRESHOLD)


async def triage_message(
    conn: sqlite3.Connection,
    message_id: int,
    provider: Provider,
    *,
    content_key: str,
    mail_from: str,
    subject: str,
    body: str,
) -> Outcome:
    analysis = await triage_analyze(
        provider, mail_from, subject, body, content_key=content_key
    )
    result = analysis.result
    decision_path = analysis.decision_path
    tokens = analysis.tokens
    model = analysis.model
    latency_ms = analysis.latency_ms
    flag_human = needs_human(result)

    if analysis.error:
        with tx(conn):
            audit.append(conn, "ticket", message_id, "rules_fallback", "triage",
                         detail={"error": analysis.error, "type": result.type})
    with tx(conn):
        ticket_id = _persist(conn, message_id, result, decision_path, model, latency_ms, tokens, flag_human)
        audit.append(
            conn, "ticket", ticket_id, "created", "triage",
            detail={
                "decision_path": decision_path,
                "needs_human": flag_human,
                "confidence": result.confidence,
                "latency_ms": latency_ms,
                "prompt_ver": PROMPT_VER,
            },
        )

    return Outcome(
        ticket_id=ticket_id,
        type=result.type,
        priority=result.priority,
        confidence=result.confidence,
        needs_human=flag_human,
        decision_path=decision_path,
        latency_ms=latency_ms,
        tokens=tokens,
    )
