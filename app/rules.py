"""规则兜底与评测基线 A。

两个用途：
1. 模型超时或连续返回非法 JSON 时的降级路径，保证不丢单。
2. 评测时的下界参照，用来证明模型带来的增量是真实存在的。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

COUNTRY_CODES = {
    "germany": "DE", "deutschland": "DE", "德国": "DE",
    "united states": "US", "usa": "US", "america": "US", "美国": "US",
    "australia": "AU", "澳大利亚": "AU", "澳洲": "AU",
    "canada": "CA", "加拿大": "CA",
    "netherlands": "NL", "holland": "NL", "荷兰": "NL",
    "france": "FR", "法国": "FR",
    "uae": "AE", "dubai": "AE", "阿联酋": "AE", "迪拜": "AE",
    "united kingdom": "GB", "uk": "GB", "england": "GB", "英国": "GB",
    "spain": "ES", "西班牙": "ES",
    "italy": "IT", "意大利": "IT",
}

QUANTITY_RE = re.compile(
    r"(\d[\d,]{0,8})\s*(?:pcs|pieces|units|sets|cartons|個|个|件|套|只)", re.IGNORECASE
)
DATE_ISO_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
DATE_SLASH_RE = re.compile(r"(\d{1,2})/(\d{1,2})/(\d{4})")
DATE_WORD_RE = re.compile(
    r"(?:by|before|until|no later than|交货期|交期)\s*(?:the\s*)?"
    r"(january|february|march|april|may|june|july|august|september|october|november|december)"
    r"\s*(\d{1,2})?",
    re.IGNORECASE,
)
MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}

SPAM_WORDS = ("unsubscribe", "退订", "seo services", "ranking on google", "crypto", "bitcoin", "web design offer")
COMPLAINT_WORDS = ("complaint", "投诉", "索赔", "claim", "damaged", "broken", "defective", "refund", "退款", "破损", "quality issue")
AFTER_SALES_WORDS = ("warranty", "售后", "replacement part", "spare part", "repair", "退换", "missing part", "installation")
CHASE_WORDS = ("follow up", "following up", "any update", "no reply", "still waiting", "when will", "催", "还没收到", "什么时候发货", "status of")


@dataclass
class RuleResult:
    type: str
    product: str | None
    quantity: int | None
    delivery_date: str | None
    country: str | None


def _first_quantity(text: str) -> int | None:
    m = QUANTITY_RE.search(text)
    if not m:
        return None
    try:
        return int(m.group(1).replace(",", ""))
    except ValueError:
        return None


def _first_date(text: str) -> str | None:
    m = DATE_ISO_RE.search(text)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    m = DATE_SLASH_RE.search(text)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    m = DATE_WORD_RE.search(text)
    if m:
        month = MONTHS[m.group(1).lower()]
        day = int(m.group(2)) if m.group(2) else 1
        return f"2027-{month:02d}-{day:02d}"
    return None


def _first_country(text: str) -> str | None:
    low = text.lower()
    for name, code in COUNTRY_CODES.items():
        if name in low:
            return code
    return None


def _first_product(text: str) -> str | None:
    m = re.search(r"(?:for|about|regarding|询价|采购)\s+(?:our\s+)?([a-z0-9\u4e00-\u9fa5][a-z0-9\s\u4e00-\u9fa5-]{3,40})", text, re.IGNORECASE)
    return m.group(1).strip() if m else None


def classify(subject: str, body: str) -> RuleResult:
    text = f"{subject}\n{body}".lower()

    if any(w in text for w in SPAM_WORDS):
        kind = "spam"
    elif any(w in text for w in COMPLAINT_WORDS):
        kind = "complaint"
    elif any(w in text for w in AFTER_SALES_WORDS):
        kind = "after_sales"
    elif any(w in text for w in CHASE_WORDS):
        kind = "chase"
    elif any(w in text for w in ("rfq", "quotation", "quote", "price", "询价", "报价", "moq")):
        kind = "inquiry"
    else:
        kind = "unknown"

    return RuleResult(
        type=kind,
        product=_first_product(body),
        quantity=_first_quantity(body),
        delivery_date=_first_date(body),
        country=_first_country(body),
    )
