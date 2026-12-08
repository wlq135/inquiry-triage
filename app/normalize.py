"""确定性归一化层（prompt v2 的核心）。

分工原则：
  模型只负责「从非结构化文本里认出这一段是什么」，
  代码负责「把认出来的这段变成规范值」。

理由来自 v1 的实测：让模型同时做抽取和格式转换，日期与国家两项
反而低于正则（69.8% → 65.1%，65.5% → 61.8%）。格式转换是确定性任务，
交给确定性代码更准、可单测、出错可定位。

边界必须说清：这一层覆盖的是通用时间与数量表达，不是为某份数据集
定制的映射表。遇到未覆盖的写法（如 "Q1 2027"、"7-10 天"）返回 None，
由上层转人工，而不是猜一个值。
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime, timedelta, timezone

# ---------------------------------------------------------------- 数量

_UNIT = r"(?:pcs|pc|pieces|piece|units?|sets?|cartons?|boxes?|個|个|件|套|只)"

_DIGIT_QTY_RE = re.compile(
    rf"(\d[\d,\u00a0 ]*)\s*(?:\.(\d+))?\s*(k|m)?\s*{_UNIT}?", re.IGNORECASE
)

_EN_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}

_ZH_DIGITS = {
    "零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9,
}

_ZH_QTY_RE = re.compile(rf"([零一二两三四五六七八九十百千]+)\s*{_UNIT}?")
_EN_WORD_QTY_RE = re.compile(
    rf"\b((?:{ '|'.join(_EN_NUMBERS) })(?:[\s-](?:hundred|thousand))?(?:[\s-](?:{'|'.join(_EN_NUMBERS)}))?)\b\s*{_UNIT}",
    re.IGNORECASE,
)


def _zh_to_int(text: str) -> int | None:
    """只处理常见量级：十几、几百、几千。不做完整中文数字语法。"""
    if "千" in text:
        head, _, tail = text.partition("千")
        head_v = _zh_to_int(head) if head else 1
        tail_v = _zh_to_int(tail) if tail else 0
        if head_v is None or tail_v is None:
            return None
        return head_v * 1000 + tail_v
    if "百" in text:
        head, _, tail = text.partition("百")
        head_v = _zh_to_int(head) if head else 1
        tail_v = _zh_to_int(tail) if tail else 0
        if head_v is None or tail_v is None:
            return None
        return head_v * 100 + tail_v
    if "十" in text:
        head, _, tail = text.partition("十")
        head_v = 1 if head == "" else _ZH_DIGITS.get(head)
        tail_v = 0 if tail == "" else _ZH_DIGITS.get(tail)
        if head_v is None or tail_v is None:
            return None
        return head_v * 10 + tail_v
    if len(text) == 1:
        return _ZH_DIGITS.get(text)
    total, ok = 0, False
    for ch in text:
        v = _ZH_DIGITS.get(ch)
        if v is None:
            return None
        total = total * 10 + v
        ok = True
    return total if ok else None


def _en_words_to_int(text: str) -> int | None:
    words = re.split(r"[\s-]+", text.lower())
    total, current = 0, 0
    for w in words:
        if w in _EN_NUMBERS:
            current += _EN_NUMBERS[w]
        elif w == "hundred":
            current = (current or 1) * 100
        elif w == "thousand":
            total += (current or 1) * 1000
            current = 0
        else:
            return None
    return total + current or None


def normalize_quantity(text: str | None) -> int | None:
    if not text:
        return None
    raw = str(text).strip()
    if not raw:
        return None

    # 以整柜、整托为单位的询价无法换算成件数，宁可返回 None 转人工，
    # 也不要让下游把「一个 40 尺柜」当成 40 件去报价。
    if re.search(r"container|柜|pallet|托盘", raw, re.IGNORECASE) and not re.search(_UNIT, raw, re.IGNORECASE):
        return None

    m = _DIGIT_QTY_RE.search(raw)
    if m:
        integer = re.sub(r"[,\u00a0 ]", "", m.group(1))
        frac = m.group(2) or ""
        try:
            value = float(f"{integer}.{frac}") if frac else float(integer)
        except ValueError:
            value = None
        if value is not None:
            suffix = (m.group(3) or "").lower()
            if suffix == "k":
                value *= 1_000
            elif suffix == "m":
                value *= 1_000_000
            if value > 0:
                return int(round(value))

    m = _ZH_QTY_RE.search(raw)
    if m:
        v = _zh_to_int(m.group(1))
        if v:
            return v

    m = _EN_WORD_QTY_RE.search(raw)
    if m:
        v = _en_words_to_int(m.group(1))
        if v:
            return v

    return None


# ---------------------------------------------------------------- 日期

_MONTHS = {
    "january": 1, "jan": 1, "february": 2, "feb": 2, "march": 3, "mar": 3,
    "april": 4, "apr": 4, "may": 5, "june": 6, "jun": 6, "july": 7, "jul": 7,
    "august": 8, "aug": 8, "september": 9, "sep": 9, "sept": 9, "october": 10,
    "oct": 10, "november": 11, "nov": 11, "december": 12, "dec": 12,
}
_MONTH_ALT = "|".join(sorted(_MONTHS, key=len, reverse=True))

_DATE_ISO_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_DATE_SLASH_RE = re.compile(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b")
_DATE_MD_Y_RE = re.compile(rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.IGNORECASE)
_DATE_D_M_Y_RE = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_ALT})\.?,?\s+(\d{{4}})\b", re.IGNORECASE)
_DATE_M_D_RE = re.compile(rf"\b({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", re.IGNORECASE)
_DATE_MONTH_ONLY_RE = re.compile(rf"\b({_MONTH_ALT})\.?\b", re.IGNORECASE)
_DATE_ZH_RE = re.compile(r"(\d{4})?\s*年?\s*(\d{1,2})\s*月\s*(\d{1,2})?\s*[日号]?")
_RELATIVE_RE = re.compile(r"(?:within|in|after)\s+(\d{1,3})\s*(day|week|month)s?", re.IGNORECASE)

_NO_DATE = re.compile(r"\basap\b|\burgent\b|\bimmediately\b|\bat once\b|尽快|急", re.IGNORECASE)


def _parse_received(received_at: str | None) -> date:
    if received_at:
        try:
            return datetime.fromisoformat(received_at).astimezone(timezone.utc).date()
        except ValueError:
            pass
    return datetime.now(timezone.utc).date()


def _safe_date(y: int, m: int, d: int) -> str | None:
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return None


def _month_end(y: int, m: int) -> str:
    return date(y, m, calendar.monthrange(y, m)[1]).isoformat()


def _infer_year(month: int, day: int | None, base: date) -> int:
    """无年份时按业务推断：已过去的月份视为次年，这是交期而不是历史日期。"""
    if day is None:
        return base.year if month >= base.month else base.year + 1
    if month > base.month:
        return base.year
    if month < base.month:
        return base.year + 1
    return base.year if (day or 1) >= base.day else base.year + 1


def normalize_date(text: str | None, received_at: str | None = None) -> str | None:
    if not text:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    if _NO_DATE.search(raw) and not re.search(r"\d", raw):
        return None

    base = _parse_received(received_at)

    m = _DATE_ISO_RE.search(raw)
    if m:
        return _safe_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    m = _DATE_MD_Y_RE.search(raw)
    if m:
        return _safe_date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))

    m = _DATE_D_M_Y_RE.search(raw)
    if m:
        return _safe_date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))

    m = _DATE_SLASH_RE.search(raw)
    if m:
        a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        # 英文邮件以月/日/年为主；第一段大于 12 时按日/月/年理解。
        month, day = (a, b) if a <= 12 or b > 12 else (b, a)
        if 1 <= month <= 12 and 1 <= day <= 31:
            return _safe_date(y, month, day)

    m = _DATE_ZH_RE.search(raw)
    if m and ("月" in raw):
        y = int(m.group(1)) if m.group(1) else None
        mo = int(m.group(2))
        d = int(m.group(3)) if m.group(3) else None
        if 1 <= mo <= 12:
            if y is None:
                y = _infer_year(mo, d, base)
            return _safe_date(y, mo, d) if d else _month_end(y, mo)

    m = _RELATIVE_RE.search(raw)
    if m:
        n, unit = int(m.group(1)), m.group(2).lower()
        delta = timedelta(days=n) if unit == "day" else timedelta(weeks=n) if unit == "week" else timedelta(days=30 * n)
        return (base + delta).isoformat()

    m = _DATE_M_D_RE.search(raw)
    if m:
        mo, d = _MONTHS[m.group(1).lower()], int(m.group(2))
        return _safe_date(_infer_year(mo, d, base), mo, d)

    m = _DATE_MONTH_ONLY_RE.search(raw)
    if m:
        mo = _MONTHS[m.group(1).lower()]
        return _month_end(_infer_year(mo, None, base), mo)

    return None


# ---------------------------------------------------------------- 国家

_COUNTRY_CODES = {
    "germany": "DE", "deutschland": "DE", "德国": "DE",
    "united states": "US", "united states of america": "US", "usa": "US", "u.s.a": "US",
    "america": "US", "美国": "US",
    "australia": "AU", "澳大利亚": "AU", "澳洲": "AU",
    "canada": "CA", "加拿大": "CA",
    "netherlands": "NL", "holland": "NL", "the netherlands": "NL", "荷兰": "NL",
    "france": "FR", "法国": "FR",
    "uae": "AE", "united arab emirates": "AE", "dubai": "AE", "阿联酋": "AE", "迪拜": "AE",
    "united kingdom": "GB", "uk": "GB", "england": "GB", "britain": "GB", "英国": "GB",
    "spain": "ES", "españa": "ES", "西班牙": "ES",
    "italy": "IT", "italia": "IT", "意大利": "IT",
    "poland": "PL", "波兰": "PL", "sweden": "SE", "瑞典": "SE",
    "norway": "NO", "挪威": "NO", "denmark": "DK", "丹麦": "DK",
    "belgium": "BE", "比利时": "BE", "switzerland": "CH", "瑞士": "CH",
    "austria": "AT", "奥地利": "AT", "portugal": "PT", "葡萄牙": "PT",
    "ireland": "IE", "爱尔兰": "IE", "finland": "FI", "芬兰": "FI",
    "japan": "JP", "日本": "JP", "south korea": "KR", "korea": "KR", "韩国": "KR",
    "singapore": "SG", "新加坡": "SG", "malaysia": "MY", "马来西亚": "MY",
    "thailand": "TH", "泰国": "TH", "vietnam": "VN", "越南": "VN",
    "indonesia": "ID", "印度尼西亚": "ID", "印尼": "ID",
    "india": "IN", "印度": "IN", "philippines": "PH", "菲律宾": "PH",
    "mexico": "MX", "墨西哥": "MX", "brazil": "BR", "巴西": "BR",
    "chile": "CL", "智利": "CL", "argentina": "AR", "阿根廷": "AR",
    "south africa": "ZA", "南非": "ZA", "egypt": "EG", "埃及": "EG",
    "saudi arabia": "SA", "沙特": "SA", "saudi": "SA", "israel": "IL", "以色列": "IL",
    "turkey": "TR", "türkiye": "TR", "土耳其": "TR", "russia": "RU", "俄罗斯": "RU",
    "new zealand": "NZ", "新西兰": "NZ",
}
_ISO2 = re.compile(r"^[A-Z]{2}$")
_KNOWN_CODES = set(_COUNTRY_CODES.values())
_NAME_KEYS = sorted(_COUNTRY_CODES, key=len, reverse=True)
_NAME_RE = re.compile(r"(?<![a-z])(?:" + "|".join(re.escape(k) for k in _NAME_KEYS) + r")(?![a-z])")
# 常见但非 ISO 的写法，必须先于两位码判断，否则 UK 会被当成合法国家码直接透传
_NON_ISO_ALIAS = {"uk": "GB", "u.k.": "GB", "usa": "US", "u.s.": "US", "u.s.a.": "US"}


def normalize_country(text: str | None) -> str | None:
    if not text:
        return None
    raw = str(text).strip()
    if not raw:
        return None

    alias = _NON_ISO_ALIAS.get(raw.lower())
    if alias:
        return alias

    lowered = raw.lower()
    m = _NAME_RE.search(lowered)
    if m:
        return _COUNTRY_CODES[m.group(0)]

    if _ISO2.match(raw) and raw in _KNOWN_CODES:
        return raw
    return None
