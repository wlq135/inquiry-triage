"""离线评测。

三条对照：
  A  规则基线      —— 证明模型带来的增量不是错觉
  C  完整流水线    —— 校验 + 修复重试 + 降级 + 置信度门限
  C' 关闭门限      —— 门限对误转人工率的取舍

指标口径写死在这里，任何人用同一份数据集都能复现。
"""

from __future__ import annotations

import json
import re
import sqlite3
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import rules as rule_mod
from .ingest import parse_eml
from .providers import Provider
from .triage import PROMPT_VER, Analysis, needs_human, triage_analyze

ROOT = Path(__file__).resolve().parent.parent
SAMPLE_DIR = ROOT / "data" / "samples"
LABEL_PATH = ROOT / "data" / "labels.jsonl"

FIELDS = ("product", "quantity", "delivery_date", "country")


def load_labels() -> list[dict[str, Any]]:
    rows = []
    with LABEL_PATH.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _norm(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", "", str(value)).lower()


def _product_hit(gold: Any, pred: Any) -> bool:
    g, p = _norm(gold), _norm(pred)
    if not g:
        return True
    if not p:
        return False
    return g in p or p in g


def _exact(gold: Any, pred: Any) -> bool:
    if gold in (None, "", 0):
        return True
    return str(gold) == str(pred)


@dataclass
class Metrics:
    label: str
    n: int = 0
    type_correct: int = 0
    field_correct: dict[str, int] = field(default_factory=dict)
    field_total: dict[str, int] = field(default_factory=dict)
    per_class_hit: dict[str, int] = field(default_factory=dict)
    per_class_total: dict[str, int] = field(default_factory=dict)
    human_routed: int = 0
    latencies: list[int] = field(default_factory=list)
    paths: dict[str, int] = field(default_factory=dict)
    errors: int = 0
    # 失败样本必须留痕：静默跳过会让准确率虚高，是这个评测最容易骗自己的地方
    failed: list[dict[str, str]] = field(default_factory=list)
    # v2 归一化层没覆盖到的表达，按字段计数，用来定位规则缺口
    gaps: dict[str, int] = field(default_factory=dict)
    # 逐条错误明细：报告必须能回答「错在哪一条」，否则无法定位改进点
    misses: list[dict[str, Any]] = field(default_factory=list)

    def add(
        self,
        gold: dict[str, Any],
        pred: dict[str, Any],
        *,
        latency_ms: int = 0,
        path: str = "",
        human: bool = False,
        gaps: list[str] | None = None,
    ) -> None:
        self.n += 1
        gt = gold["type"]
        self.per_class_total[gt] = self.per_class_total.get(gt, 0) + 1
        if pred.get("type") == gt:
            self.type_correct += 1
            self.per_class_hit[gt] = self.per_class_hit.get(gt, 0) + 1
        else:
            self.misses.append({"id": gold.get("id"), "field": "type", "gold": gt, "pred": pred.get("type")})

        for name in FIELDS:
            if gold.get(name) in (None, "", 0):
                continue
            self.field_total[name] = self.field_total.get(name, 0) + 1
            ok = _product_hit(gold.get(name), pred.get(name)) if name == "product" else _exact(gold.get(name), pred.get(name))
            self.field_correct[name] = self.field_correct.get(name, 0) + int(ok)
            if not ok:
                self.misses.append({
                    "id": gold.get("id"), "field": name,
                    "gold": gold.get(name), "pred": pred.get(name),
                })

        for gap in gaps or []:
            field_name = gap.split(":", 1)[0]
            self.gaps[field_name] = self.gaps.get(field_name, 0) + 1

        self.human_routed += int(human)
        if latency_ms:
            self.latencies.append(latency_ms)
        if path:
            self.paths[path] = self.paths.get(path, 0) + 1

    def result(self) -> dict[str, Any]:
        type_acc = self.type_correct / self.n if self.n else 0.0
        recalls = {
            k: (self.per_class_hit.get(k, 0) / v) for k, v in self.per_class_total.items()
        }
        fields = {
            k: (self.field_correct.get(k, 0) / self.field_total[k]) for k in self.field_total
        }
        lat = sorted(self.latencies)
        p50 = statistics.median(lat) if lat else 0
        p95 = lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else 0
        return {
            "label": self.label,
            "n": self.n,
            "type_acc": round(type_acc, 4),
            "macro_recall": round(sum(recalls.values()) / len(recalls), 4) if recalls else 0.0,
            "recalls": {k: round(v, 3) for k, v in sorted(recalls.items())},
            "fields": {k: round(v, 4) for k, v in fields.items()},
            "human_rate": round(self.human_routed / self.n, 4) if self.n else 0.0,
            "p50_ms": int(p50),
            "p95_ms": int(p95),
            "paths": self.paths,
            "errors": self.errors,
            "failed": self.failed,
            "gaps": self.gaps,
            "misses": self.misses,
        }


def run_rules(labels: list[dict[str, Any]]) -> Metrics:
    m = Metrics("A 规则基线")
    for row in labels:
        path = SAMPLE_DIR / row["filename"]
        parsed = parse_eml(path)
        guess = rule_mod.classify(parsed.subject, parsed.body)
        m.add(
            row,
            {
                "type": guess.type,
                "product": guess.product,
                "quantity": guess.quantity,
                "delivery_date": guess.delivery_date,
                "country": guess.country,
            },
        )
    return m


async def collect_predictions(
    labels: list[dict[str, Any]], provider: Provider, *, prompt: str = "v1"
) -> list[dict[str, Any]]:
    """只跑一次模型，把结果缓存下来。

    置信度门限只改变「是否转人工」的判定，不改变模型输出，
    因此 C 与 C' 必须在同一批预测上计算，否则既浪费一轮推理，
    也会因为模型非确定性让两个口径横向比较失去意义。
    """
    if prompt == "v2":
        from .triage_v2 import triage_analyze_v2

    preds: list[dict[str, Any]] = []
    for row in labels:
        path = SAMPLE_DIR / row["filename"]
        parsed = parse_eml(path)
        try:
            if prompt == "v2":
                analysis: Analysis = await triage_analyze_v2(
                    provider, parsed.mail_from, parsed.subject, parsed.body,
                    content_key=parsed.content_hash, received_at=parsed.received_at, strict=True,
                )
            else:
                analysis = await triage_analyze(
                    provider, parsed.mail_from, parsed.subject, parsed.body,
                    content_key=parsed.content_hash, strict=True,
                )
            preds.append({"row": row, "analysis": analysis, "error": None})
        except Exception as exc:  # noqa: BLE001
            preds.append({
                "row": row,
                "analysis": None,
                "error": f"{type(exc).__name__}: {str(exc)[:160]}",
            })
    return preds


def metrics_from(preds: list[dict[str, Any]], *, gate: bool, label: str | None = None) -> Metrics:
    m = Metrics(label or ("C 完整流水线" if gate else "C' 关闭置信度门限"))
    for item in preds:
        row, analysis, error = item["row"], item["analysis"], item["error"]
        if analysis is None:
            m.errors += 1
            m.failed.append({"id": row["id"], "gold": row["type"], "error": error or "unknown"})
            continue
        m.add(
            row,
            analysis.result.model_dump(),
            latency_ms=analysis.latency_ms,
            path=analysis.decision_path,
            # v2 的归一化缺口在生产路径上会强制转人工，评测必须同口径，
            # 否则报出来的转人工率与线上行为不一致
            human=needs_human(analysis.result, gate=gate) or bool(analysis.gaps),
            gaps=analysis.gaps,
        )
    return m


async def run_pipeline(labels: list[dict[str, Any]], provider: Provider, *, gate: bool = True) -> Metrics:
    return metrics_from(await collect_predictions(labels, provider), gate=gate)


def to_markdown(results: list[dict[str, Any]]) -> str:
    head = "| 指标 | " + " | ".join(r["label"] for r in results) + " |"
    sep = "|---|" + "---|" * len(results)
    rows = [head, sep]

    def row(name: str, fn) -> str:
        return f"| {name} | " + " | ".join(str(fn(r)) for r in results) + " |"

    rows.append(row("样本数", lambda r: r["n"]))
    rows.append(row("类型准确率", lambda r: f"{r['type_acc']:.1%}"))
    rows.append(row("宏平均召回", lambda r: f"{r['macro_recall']:.1%}"))
    for f in FIELDS:
        rows.append(row(f"字段准确率 {f}", lambda r, f=f: f"{r['fields'].get(f, 0):.1%}"))
    rows.append(row("转人工率", lambda r: f"{r['human_rate']:.1%}"))
    rows.append(row("P50 延迟", lambda r: f"{r['p50_ms']} ms"))
    rows.append(row("P95 延迟", lambda r: f"{r['p95_ms']} ms"))
    rows.append(row("判定路径", lambda r: ", ".join(f"{k}:{v}" for k, v in r["paths"].items()) or "-"))
    rows.append(row("失败样本数", lambda r: r.get("errors", 0)))
    rows.append(row("归一化缺口", lambda r: ", ".join(f"{k}:{v}" for k, v in r.get("gaps", {}).items()) or "-"))
    return "\n".join(rows)


def delta_section(base: dict[str, Any], new: dict[str, Any]) -> str:
    """版本对比表。这张表才是 prompt 迭代的产出物，单项指标本身不说明问题。"""
    lines = [f"| 指标 | {base['label']} | {new['label']} | 变化 |", "|---|---|---|---|"]

    def fmt(value: float, pct: bool = True) -> str:
        return f"{value:.1%}" if pct else str(value)

    def add(name: str, a: float, b: float, pct: bool = True, better: str = "up") -> None:
        delta = b - a
        shown = f"{delta:+.1%}" if pct else f"{delta:+d}"
        if abs(delta) <= 1e-9:
            arrow = "持平"
        elif better == "neutral":
            # 转人工率是安全与人力成本的权衡，没有单向好坏，只报变化量
            arrow = shown
        else:
            improved = delta > 0 if better == "up" else delta < 0
            arrow = ("改善 " if improved else "倒退 ") + shown
        lines.append(f"| {name} | {fmt(a, pct)} | {fmt(b, pct)} | {arrow} |")

    add("类型准确率", base["type_acc"], new["type_acc"])
    add("宏平均召回", base["macro_recall"], new["macro_recall"])
    for f in FIELDS:
        add(f"字段 {f}", base["fields"].get(f, 0), new["fields"].get(f, 0))
    add("转人工率", base["human_rate"], new["human_rate"], better="neutral")
    add("P50 延迟", base["p50_ms"], new["p50_ms"], pct=False, better="down")
    add("P95 延迟", base["p95_ms"], new["p95_ms"], pct=False, better="down")
    add("失败样本数", base.get("errors", 0), new.get("errors", 0), pct=False, better="down")
    return "\n".join(lines)


def failure_section(results: list[dict[str, Any]]) -> str:
    lines = []
    for r in results:
        if not r.get("failed"):
            continue
        lines.append(f"\n### {r['label']} 失败样本\n")
        lines.append("| 样本 | 标注类型 | 异常 |")
        lines.append("|---|---|---|")
        for f in r["failed"]:
            lines.append(f"| {f['id']} | {f['gold']} | {f['error']} |")
    return "\n".join(lines)


def miss_section(results: list[dict[str, Any]], limit: int = 30) -> str:
    """逐条错判明细。没有这张表，报告只能说明错了几条，不能说明错在哪里。"""
    lines = []
    for r in results:
        misses = r.get("misses") or []
        if not misses:
            continue
        lines.append(f"\n### {r['label']} 错判明细（{len(misses)} 条）\n")
        lines.append("| 样本 | 字段 | 标注 | 预测 |")
        lines.append("|---|---|---|---|")
        for m in misses[:limit]:
            lines.append(f"| {m['id']} | {m['field']} | {m['gold']} | {m['pred']} |")
        if len(misses) > limit:
            lines.append(f"| ... | 另有 {len(misses) - limit} 条 | | |")
    return "\n".join(lines)


def save_run(conn: sqlite3.Connection, results: list[dict[str, Any]], provider: str) -> None:
    conn.execute(
        "INSERT INTO eval_runs(dataset_ver, prompt_ver, provider, metrics_json) VALUES (?, ?, ?, ?)",
        ("labels-v1", PROMPT_VER, provider, json.dumps(results, ensure_ascii=False)),
    )
