"""归一化层的单元测试。

这一层是纯函数，不依赖模型，所以必须逐条锁住：它是 v2 唯一新增的
确定性组件，一旦这里错，v2 的全部指标都不可信。
"""

from __future__ import annotations

import pytest

from app.normalize import normalize_country, normalize_date, normalize_quantity

BASE = "2026-11-20T09:00:00+00:00"


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("200 pcs", 200),
        ("2,000 pcs of mugs", 2000),
        ("2.5k units", 2500),
        ("1 200 件", 1200),
        ("five thousand units", 5000),
        ("twenty-five boxes", 25),
        ("两千件", 2000),
        ("一千五百套", 1500),
        ("MOQ 500pcs", 500),
        (None, None),
        ("", None),
        ("we need a quotation", None),
        # 整柜无法换算成件数，必须返回 None 交给人，不能当成 40 件
        ("one 40ft container", None),
        ("one pallet", None),
    ],
)
def test_quantity(raw, expected) -> None:
    assert normalize_quantity(raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("January 15, 2027", "2027-01-15"),
        ("2027-04-15", "2027-04-15"),
        ("15 March 2027", "2027-03-15"),
        ("4/15/2027", "2027-04-15"),
        ("15/4/2027", "2027-04-15"),
        ("2027年3月15日", "2027-03-15"),
        # 无年份时按交期推断：11 月收到的「3 月」是次年
        ("3月15日", "2027-03-15"),
        ("April 15", "2027-04-15"),
        ("before end of March", "2027-03-31"),
        ("within 30 days", "2026-12-20"),
        ("in 3 weeks", "2026-12-11"),
        # 无法确定具体日期的一律返回 None，交给人工，不猜
        ("ASAP", None),
        ("urgent delivery", None),
        ("Q1 2027", None),
        (None, None),
    ],
)
def test_date(raw, expected) -> None:
    assert normalize_date(raw, BASE) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Germany", "DE"),
        ("Deutschland", "DE"),
        ("the Netherlands", "NL"),
        ("DE", "DE"),
        ("UK", "GB"),
        ("UAE", "AE"),
        ("Dubai", "AE"),
        ("美国", "US"),
        ("西班牙", "ES"),
        # 不在名单里的两位码不能直接透传，否则脏数据会被当成合法国家
        ("ZZ", None),
        ("Saigon", None),
        ("EMEA", None),
        (None, None),
    ],
)
def test_country(raw, expected) -> None:
    assert normalize_country(raw) == expected


def test_date_inference_across_year_boundary() -> None:
    """无年份时按交期语义推断，而不是按历史日期。"""
    # 11 月收到的「1 月」是次年
    assert normalize_date("January 15", "2026-11-20T09:00:00+00:00") == "2027-01-15"
    # 同月同日的日期已过，交期只能指次年，否则等于要求过去交货
    assert normalize_date("January 15", "2026-01-20T09:00:00+00:00") == "2027-01-15"
    # 同月但还没到，仍是当年
    assert normalize_date("January 25", "2026-01-20T09:00:00+00:00") == "2026-01-25"
