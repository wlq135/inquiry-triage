"""prompt v2 的流水线测试。

三条约束：
1. 模型只输出原文片段时必须正确归一化
2. 抽取到了内容但归一化没覆盖时必须转人工，不能带着未知数量出报价
3. 模型连续返回非法 JSON 时降级到规则并标记转人工
"""

from __future__ import annotations

import json

import pytest

from app.providers.base import Completion
from app.triage_v2 import triage_analyze_v2

RECEIVED = "2026-11-20T09:00:00+00:00"


class Stub:
    """返回固定 JSON 的替身，用来精确控制抽取环节的输入。"""

    name = "stub"
    model = "stub-v0"

    def __init__(self, payload: dict):
        self.payload = payload

    async def complete(self, system: str, user: str, key: str | None = None) -> Completion:
        return Completion(text=json.dumps(self.payload, ensure_ascii=False), tokens=12, model=self.model)


async def test_raw_fragments_are_normalized() -> None:
    provider = Stub({
        "type": "inquiry",
        "confidence": 0.93,
        "product": "ceramic mugs",
        "quantity": "two thousand units",
        "delivery": "March 31, 2027",
        "country": "the Netherlands",
    })
    analysis = await triage_analyze_v2(
        provider, "buyer@example.com", "RFQ mugs", "body", content_key="k1",
        received_at=RECEIVED, strict=True,
    )
    result = analysis.result
    assert result.type == "inquiry"
    assert result.quantity == 2000
    assert result.delivery_date == "2027-03-31"
    assert result.country == "NL"
    assert result.priority == "p2"
    assert analysis.gaps == []


async def test_uncovered_expression_leaves_field_null_and_records_gap() -> None:
    """归一化没覆盖时字段留空，缺口进入审计，而不是猜一个值。"""
    provider = Stub({
        "type": "inquiry",
        "confidence": 0.9,
        "product": "glass candle holders",
        "quantity": "one 40ft container",
        "delivery": "Q1 2027",
        "country": "Germany",
    })
    analysis = await triage_analyze_v2(
        provider, "buyer@example.com", "RFQ", "body", content_key="k2",
        received_at=RECEIVED, strict=True,
    )
    assert analysis.result.quantity is None
    assert analysis.result.delivery_date is None
    assert analysis.result.country == "DE"
    assert "quantity:one 40ft container" in analysis.gaps
    assert "delivery:Q1 2027" in analysis.gaps


async def test_non_json_falls_back_to_rules() -> None:
    class Broken:
        name = "broken"
        model = "broken-v0"

        async def complete(self, system: str, user: str, key: str | None = None) -> Completion:
            return Completion(text="not json at all", tokens=8, model=self.model)

    analysis = await triage_analyze_v2(
        Broken(), "buyer@example.com", "Complaint: damaged mugs",
        "Several pieces were broken on arrival.", content_key="k3",
        received_at=RECEIVED, strict=False,
    )
    assert analysis.decision_path == "rules"
    assert analysis.error
    assert analysis.result.type == "complaint"


async def test_strict_mode_raises_instead_of_hiding_failure() -> None:
    class Broken:
        name = "broken"
        model = "broken-v0"

        async def complete(self, system: str, user: str, key: str | None = None) -> Completion:
            return Completion(text="", tokens=0, model=self.model)

    with pytest.raises(Exception):
        await triage_analyze_v2(
            Broken(), "a@b.c", "s", "b", content_key="k4", received_at=RECEIVED, strict=True,
        )
