"""分诊节点 prompt v2：抽取与归一化分离。

v1 让模型一次完成三件事：分类、抽取、格式归一化（日期转 YYYY-MM-DD、
国家转 ISO 码）。实测结果是日期与国家两项反而低于正则，原因是格式
转换属于确定性任务，模型在这类任务上没有优势，反而会消耗注意力。

v2 把职责切开：
  模型  只做「这一段是什么」，输出原文片段，不做任何转换
  代码  把片段转成规范值，见 normalize.py

对外契约不变：仍然返回 triage.TriageResult / triage.Analysis，
因此下游 persist、草稿、审批、评测都无需修改，v1 与 v2 可以在同一批
数据上直接对比。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator

from . import audit, normalize
from .db import tx
from .providers import Provider
from .triage import (
    MODEL_TIMEOUT,
    Analysis,
    Outcome,
    TriageResult,
    _persist,
    extract_json,
    needs_human,
    resolve_priority,
)

PROMPT_VER = "v2"

SYSTEM_PROMPT = """你是外贸制造企业的询价邮件信息抽取员。只输出 JSON，不要任何解释文字。

你的唯一职责是从原文里定位信息。不允许做格式转换、翻译、单位换算或推断。

字段：
- type: inquiry(询价/报价请求) | chase(催单/追问进度) | complaint(投诉/索赔/质量异议) | after_sales(售后/维修/备件/安装) | spam(推广/垃圾) | unknown(无法判断)
- confidence: 0 到 1 的小数，表示你对 type 判断的把握
- product: 客户提到的产品名称，逐字摘录原文片段；没有则 null
- quantity: 消息里出现的订单数量原文片段，逐字摘录；没有则 null
- delivery: 交期的原文片段，逐字摘录；没有则 null
- country: 目的地的原文片段，逐字摘录；没有则 null

quantity 的范围（容易判错，单独说明）：
- 询价里的采购量、催单里提到的已下单量、投诉里涉及的出货量、售后里提到的已交付量，都要摘录。
- 例如「One of the 200 pcs glass candle holders arrived broken」，quantity 应摘录 "200 pcs"，因为它是这笔订单的数量，后续查单和算赔付都要用到。
- 只有完全没有数量的邮件才填 null。

摘录要求（这一条最重要）：
- 看到 "March 31, 2027" 就原样写 "March 31, 2027"，不要改成 2027-03-31。
- 看到 "two thousand units" 就原样写，不要写成 2000。
- 看到 "the Netherlands" 就原样写，不要改成 NL。
- 原文是中文就摘录中文，不要翻译成英文；原文是英文就摘录英文，不要翻译成中文。
- 只摘录，不要补全、不要计算、不要合并多个值。

判断原则：
- 只要出现索赔、破损、质量异议，即便同时提到订单，也归 complaint。
- 只追问已下单进度、未收到回复的，归 chase，不要归 inquiry。
- 明显是推销服务、SEO、加密币的，归 spam。
- 信息不足以判断时填 unknown，不要猜。

输出格式示例：
{"type":"inquiry","confidence":0.95,"product":"ceramic mugs","quantity":"200 pcs","delivery":"January 15, 2027","country":"Germany"}"""

USER_TEMPLATE = """发件人: {mail_from}
收件时间: {received_at}
主题: {subject}

正文:
{body}"""


class Extracted(BaseModel):
    """v2 的中间结构：所有字段都是原文片段，不做类型收敛。"""

    type: str
    confidence: float = Field(ge=0.0, le=1.0)
    product: str | None = None
    quantity: str | None = None
    delivery: str | None = None
    country: str | None = None

    @field_validator("type")
    @classmethod
    def _type_allowed(cls, v: str) -> str:
        allowed = {"inquiry", "chase", "complaint", "after_sales", "spam", "unknown"}
        if v not in allowed:
            raise ValueError(f"type 必须是 {sorted(allowed)} 之一")
        return v

    @field_validator("product", "quantity", "delivery", "country", mode="before")
    @classmethod
    def _coerce_text(cls, v: Any) -> str | None:
        # 模型偶尔把数字直接写出来，这里统一成字符串交给归一化层处理，
        # 不要因此判整条记录非法。
        if v is None or v == "":
            return None
        if isinstance(v, (int, float)):
            return str(v)
        if isinstance(v, str):
            return v.strip() or None
        return str(v)


def _build_user(mail_from: str, subject: str, body: str, received_at: str) -> str:
    return USER_TEMPLATE.format(
        mail_from=mail_from, received_at=received_at, subject=subject, body=body[:6000]
    )


async def _extract(provider: Provider, user: str, key: str) -> tuple[Extracted, int, str]:
    completion = await asyncio.wait_for(
        provider.complete(SYSTEM_PROMPT, user, key=key), timeout=MODEL_TIMEOUT
    )
    return Extracted(**extract_json(completion.text)), completion.tokens, completion.model


async def _extract_with_repair(
    provider: Provider, user: str, key: str
) -> tuple[Extracted, int, str, str]:
    try:
        extracted, tokens, model = await _extract(provider, user, key)
        return extracted, tokens, model, "model"
    except (ValidationError, ValueError, KeyError, TypeError) as first_error:
        repair_user = f"{user}\n\n上一次输出不合法：{str(first_error)[:400]}\n只输出修正后的 JSON。"
        completion = await asyncio.wait_for(
            provider.complete(SYSTEM_PROMPT, repair_user, key=f"{key}#fix"), timeout=MODEL_TIMEOUT
        )
        return Extracted(**extract_json(completion.text)), completion.tokens, completion.model, "model_retry"


def _to_result(extracted: Extracted, received_at: str) -> tuple[TriageResult, list[str]]:
    """归一化并返回未覆盖的表达，供审计与后续补规则。"""
    gaps: list[str] = []

    quantity = normalize.normalize_quantity(extracted.quantity)
    if extracted.quantity and quantity is None:
        gaps.append(f"quantity:{extracted.quantity[:40]}")

    delivery = normalize.normalize_date(extracted.delivery, received_at)
    if extracted.delivery and delivery is None:
        gaps.append(f"delivery:{extracted.delivery[:40]}")

    country = normalize.normalize_country(extracted.country)
    if extracted.country and country is None:
        gaps.append(f"country:{extracted.country[:40]}")

    result = TriageResult(
        type=extracted.type,
        priority=None,
        confidence=extracted.confidence,
        product=extracted.product,
        quantity=quantity,
        delivery_date=delivery,
        country=country,
    )
    return resolve_priority(result), gaps


async def triage_analyze_v2(
    provider: Provider,
    mail_from: str,
    subject: str,
    body: str,
    *,
    content_key: str,
    received_at: str,
    strict: bool = False,
) -> Analysis:
    """纯函数版本，供评测使用。归一化失败不降级到规则，而是留空转人工。"""
    started = time.perf_counter()
    try:
        extracted, tokens, model, path = await _extract_with_repair(
            provider, _build_user(mail_from, subject, body, received_at), content_key
        )
        result, gaps = _to_result(extracted, received_at)
        return Analysis(
            result, path, tokens, model,
            int((time.perf_counter() - started) * 1000), gaps=gaps,
        )

    except Exception as exc:  # noqa: BLE001
        if strict:
            raise
        from . import rules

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
        analysis = Analysis(
            result, "rules", 0, provider.model, int((time.perf_counter() - started) * 1000),
            error=str(exc)[:400],
        )
        return analysis


async def triage_message_v2(
    conn: sqlite3.Connection,
    message_id: int,
    provider: Provider,
    *,
    content_key: str,
    mail_from: str,
    subject: str,
    body: str,
    received_at: str,
) -> Outcome:
    analysis = await triage_analyze_v2(
        provider, mail_from, subject, body,
        content_key=content_key, received_at=received_at,
    )
    result = analysis.result
    flag_human = needs_human(result)
    gaps = getattr(analysis, "gaps", []) or []

    # 抽取到了内容但归一化没覆盖，说明规则有缺口。这种情况必须转人工：
    # 让报价带着一个没算清的数量出去，比多花几分钟核对更贵。
    if gaps:
        flag_human = True

    if analysis.error:
        with tx(conn):
            audit.append(conn, "ticket", message_id, "rules_fallback", "triage_v2",
                         detail={"error": analysis.error, "type": result.type})
    with tx(conn):
        ticket_id = _persist(
            conn, message_id, result, analysis.decision_path, analysis.model,
            analysis.latency_ms, analysis.tokens, flag_human, prompt_ver=PROMPT_VER,
        )
        audit.append(
            conn, "ticket", ticket_id, "created", "triage_v2",
            detail={
                "decision_path": analysis.decision_path,
                "needs_human": flag_human,
                "confidence": result.confidence,
                "latency_ms": analysis.latency_ms,
                "prompt_ver": PROMPT_VER,
                "normalization_gaps": gaps,
            },
        )

    return Outcome(
        ticket_id=ticket_id,
        type=result.type,
        priority=result.priority or "p3",
        confidence=result.confidence,
        needs_human=flag_human,
        decision_path=analysis.decision_path,
        latency_ms=analysis.latency_ms,
        tokens=analysis.tokens,
    )
