"""生成 60 封标注样本。

为什么用脚本生成而不是手写：标注必须和正文严格一致，
否则评测指标没有意义。这里先定字段值，再由模板渲染文本，
标注天然正确、可复现（固定随机种子）。

关键约束：每个模板必须显式声明它真正用到的字段。真实邮件经常不写
数量和目的地，标注就不能凭空补齐，否则模型答对反而被判错。
缺字段的样本本身也是评测内容：它检验模型在信息缺失时是否返回 null。

类型配额：inquiry 25 / after_sales 12 / chase 10 / complaint 8 / spam 5
"""

from __future__ import annotations

import json
import random
from dataclasses import asdict, dataclass
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "data" / "samples"
LABELS = ROOT / "data" / "labels.jsonl"

PRODUCTS = [
    ("ceramic mugs", "陶瓷马克杯"),
    ("stainless steel bottles", "不锈钢保温杯"),
    ("silicone kitchen utensils", "硅胶厨具"),
    ("crystal trophies", "水晶奖杯"),
    ("acrylic display stands", "亚克力展示架"),
    ("cotton tote bags", "棉麻手提袋"),
    ("bamboo cutting boards", "竹砧板"),
    ("glass candle holders", "玻璃烛台"),
    ("brass keychains", "黄铜钥匙扣"),
    ("wooden photo frames", "木质相框"),
]

COUNTRIES = [
    ("Germany", "德国", "DE"),
    ("the United States", "美国", "US"),
    ("Australia", "澳大利亚", "AU"),
    ("Canada", "加拿大", "CA"),
    ("the Netherlands", "荷兰", "NL"),
    ("France", "法国", "FR"),
    ("the UAE", "阿联酋", "AE"),
    ("the United Kingdom", "英国", "GB"),
    ("Spain", "西班牙", "ES"),
    ("Italy", "意大利", "IT"),
]

QUANTITIES = [200, 300, 500, 800, 1000, 1500, 2000, 3000, 5000]

DATES = ["2027-01-15", "2027-02-01", "2027-02-20", "2027-03-10", "2027-03-31", "2027-04-15"]

COMPANIES = [
    ("Nordic Home GmbH", "Anna Weber"),
    ("Blue Harbor Trading LLC", "Michael Reed"),
    ("Southern Cross Imports", "Olivia Bennett"),
    ("Maple & Co.", "Daniel Roy"),
    ("De Vries Interiors", "Sanne de Vries"),
    ("Maison Lumière", "Claire Dubois"),
    ("Gulf Gift Trading", "Rashid Al Mansoori"),
    ("Thames Retail Group", "Emma Clarke"),
    ("Casa Verde SL", "Javier Moreno"),
    ("Bella Casa SRL", "Giulia Rossi"),
]

CN_COMPANIES = [
    ("深圳市鑫泽贸易有限公司", "陈晓明"),
    ("义乌市百汇进出口", "王丽"),
    ("广州朗盛礼品", "李建华"),
]

INQUIRY_EN = [
    (
        "We are looking for {qty} pcs of {product} for our retail chain in {country}. "
        "Could you send your best FOB price and lead time? We need delivery by {date}.",
        {"qty", "product", "country", "date"},
    ),
    (
        "Please quote {qty} {product}, shipped to {country}, delivery before {date}. "
        "Also advise your MOQ, carton dimensions and whether custom logo is possible.",
        {"qty", "product", "country", "date"},
    ),
    (
        "Our customer asked for {qty} {product} for a project in {country}. "
        "Kindly share a quotation and confirm you can ship before {date}.",
        {"qty", "product", "country", "date"},
    ),
]

INQUIRY_CN = [
    (
        "你好，我们计划采购 {qty_cn} 个{product_cn}，发往{country_cn}，"
        "希望 {date} 前到货，请报 FOB 价和交期。",
        {"qty", "product", "country", "date"},
    ),
    (
        "您好，客户要 {qty_cn} 套{product_cn}，目的地{country_cn}，"
        "交期要求 {date}，麻烦报价并确认能否按时发货。",
        {"qty", "product", "country", "date"},
    ),
]

CHASE_EN = [
    (
        "Following up on our inquiry last week about {qty} {product}. "
        "Any update on the quotation? We have not received a reply.",
        {"qty", "product"},
    ),
    (
        "Still waiting for your PI for the {qty} {product} order for {country}. "
        "When will you send it? Our deadline is {date}.",
        {"qty", "product", "country", "date"},
    ),
    (
        "Could you check the status of our order? We asked for {qty} {product} and "
        "have not heard back since the sample approval.",
        {"qty", "product"},
    ),
]

COMPLAINT_EN = [
    (
        "We received the shipment of {qty} {product} and 12 cartons were damaged. "
        "We need a claim and a replacement plan before {date}.",
        {"qty", "product", "date"},
    ),
    (
        "Quality issue: the {product} do not match the approved sample. "
        "We request a refund for the {qty} units delivered to {country}.",
        {"qty", "product", "country"},
    ),
    (
        "This is a formal complaint. Out of {qty} {product}, 40 pieces are defective. "
        "Please advise compensation and corrective action.",
        {"qty", "product"},
    ),
]

AFTER_SALES_EN = [
    (
        "One of the {qty} {product} arrived with a missing part. "
        "Please send a replacement part under warranty.",
        {"qty", "product"},
    ),
    (
        "We need installation guidance for the {product} we bought last month. "
        "Is there a manual or video available?",
        {"product"},
    ),
    (
        "Two of the {product} stopped working after one week. "
        "What is your warranty procedure for {country} customers?",
        {"product", "country"},
    ),
]

SPAM_EN = [
    "We can help you rank on Google page one. SEO services for exporters, "
    "reply to get a free audit. Unsubscribe anytime.",

    "Crypto payment integration for your store with 0.5% fee. "
    "Book a demo today. If you do not want updates, unsubscribe here.",

    "Professional web design offer: new website in 7 days, 50% discount this month. "
    "Reply STOP to unsubscribe.",
]

NOTE_EN = "Please confirm and revert at your earliest convenience."

# 难例：真实邮件很少把意图写在关键词上。
# 这几条故意避开规则词表，用语义表达意图，用来检验模型是否真的在读内容。
HARD_INQUIRY = (
    "We had some quality problems with the previous batch, but our customer now wants a new order: "
    "{qty} pcs of {product} for {country}, delivery by {date}. Please send your quotation.",
    {"qty", "product", "country", "date"},
)

HARD_COMPLAINT = (
    "The last shipment of {qty} {product} is not what we agreed. "
    "40 pieces are cracked and our customer is asking us to cover the cost. "
    "Please advise before {date}.",
    {"qty", "product", "date"},
)

HARD_CHASE = (
    "Any news on our PO? We placed it three weeks ago for {qty} {product} to {country} "
    "and our production team is asking for the schedule.",
    {"qty", "product", "country"},
)


@dataclass
class Case:
    id: str
    filename: str
    type: str
    subject: str
    body: str
    product: str | None
    quantity: int | None
    delivery_date: str | None
    country: str | None


def _fmt_date_phrase(date: str, lang: str) -> str:
    d = datetime.strptime(date, "%Y-%m-%d")
    if lang == "cn":
        # 中文邮件不会写 ISO 日期，写成 2027年1月15日 才符合真实场景，
        # 也让归一化层的中文分支真正被覆盖到
        return f"{d.year}年{d.month}月{d.day}日"
    return d.strftime("%B %-d, %Y")


def build_cases(seed: int = 20261207) -> list[Case]:
    rng = random.Random(seed)
    cases: list[Case] = []
    idx = 1

    def add(kind: str, subject: str, body: str, product, quantity, date, country, used: set[str]) -> None:
        nonlocal idx
        cid = f"m{idx:03d}"
        cases.append(
            Case(
                cid, f"{cid}.eml", kind, subject, body,
                product if "product" in used else None,
                quantity if "qty" in used else None,
                date if "date" in used else None,
                country if "country" in used else None,
            )
        )
        idx += 1

    # inquiry 25：英文 18 + 中文 7
    for i in range(25):
        product_en, product_cn = PRODUCTS[i % len(PRODUCTS)]
        country_en, country_cn, code = COUNTRIES[i % len(COUNTRIES)]
        qty = QUANTITIES[(i * 3) % len(QUANTITIES)]
        date = DATES[i % len(DATES)]

        if i < 18:
            tpl, used = INQUIRY_EN[i % len(INQUIRY_EN)]
            body = tpl.format(
                qty=qty, product=product_en, country=country_en,
                date=_fmt_date_phrase(date, "en"),
            )
            subject = f"RFQ: {qty} pcs {product_en} to {country_en}"
            if i % 3 == 2:
                subject = f"Quotation request - {product_en} ({qty} units)"
            if i in (6, 12):
                hard_tpl, used = HARD_INQUIRY
                body = hard_tpl.format(
                    qty=qty, product=product_en, country=country_en,
                    date=_fmt_date_phrase(date, "en"),
                )
                subject = f"New order enquiry - {product_en}"
            add("inquiry", subject, f"{body}\n\n{NOTE_EN}", product_en, qty, date, code, used)
        else:
            tpl, used = INQUIRY_CN[i % len(INQUIRY_CN)]
            body = tpl.format(
                qty_cn=qty, product_cn=product_cn, country_cn=country_cn,
                date=_fmt_date_phrase(date, "cn"),
            )
            add("inquiry", f"询价：{product_cn} {qty} 个", body, product_cn, qty, date, code, used)

    # chase 10
    for i in range(10):
        product_en, _ = PRODUCTS[(i + 3) % len(PRODUCTS)]
        country_en, _, code = COUNTRIES[(i + 5) % len(COUNTRIES)]
        qty = QUANTITIES[(i + 2) % len(QUANTITIES)]
        date = DATES[(i + 1) % len(DATES)]
        tpl, used = CHASE_EN[i % len(CHASE_EN)]
        body = tpl.format(
            qty=qty, product=product_en, country=country_en, date=_fmt_date_phrase(date, "en")
        )
        subject = f"Follow up: {product_en} order"
        if i in (3, 7):
            hard_tpl, used = HARD_CHASE
            body = hard_tpl.format(qty=qty, product=product_en, country=country_en)
            subject = f"Re: {product_en} production schedule"
        add("chase", subject, body, product_en, qty, date, code, used)

    # complaint 8
    for i in range(8):
        product_en, _ = PRODUCTS[(i + 5) % len(PRODUCTS)]
        _, _, code = COUNTRIES[(i + 2) % len(COUNTRIES)]
        qty = QUANTITIES[(i + 4) % len(QUANTITIES)]
        date = DATES[(i + 3) % len(DATES)]
        tpl, used = COMPLAINT_EN[i % len(COMPLAINT_EN)]
        body = tpl.format(
            qty=qty, product=product_en, country=COUNTRIES[(i + 2) % len(COUNTRIES)][0],
            date=_fmt_date_phrase(date, "en"),
        )
        subject = f"Complaint: damaged {product_en}"
        if i in (2, 5):
            hard_tpl, used = HARD_COMPLAINT
            body = hard_tpl.format(
                qty=qty, product=product_en,
                date=_fmt_date_phrase(date, "en"),
            )
            subject = f"Issue with last shipment - {product_en}"
        add("complaint", subject, body, product_en, qty, date, code, used)

    # after_sales 12
    for i in range(12):
        product_en, _ = PRODUCTS[(i + 7) % len(PRODUCTS)]
        country_en, _, code = COUNTRIES[(i + 4) % len(COUNTRIES)]
        qty = QUANTITIES[(i + 6) % len(QUANTITIES)]
        tpl, used = AFTER_SALES_EN[i % len(AFTER_SALES_EN)]
        body = tpl.format(qty=qty, product=product_en, country=country_en)
        add("after_sales", f"After-sales: {product_en}", body, product_en, qty, None, code, used)

    # spam 5
    for i in range(5):
        body = SPAM_EN[i % len(SPAM_EN)]
        add("spam", "Quick question about your website" if i % 2 == 0 else "Partnership proposal",
            body, None, None, None, None, set())

    return cases


def render_eml(case: Case, index: int) -> bytes:
    # 中文询价是第 19 到 25 封，即 index 18 到 24，其余用英文公司名
    is_cn_mail = 18 <= index < 25
    company, person = (
        CN_COMPANIES[index % len(CN_COMPANIES)] if is_cn_mail
        else COMPANIES[index % len(COMPANIES)]
    )
    slug = person.split()[0].lower().replace(" ", "") if person.isascii() else "contact"
    domain = company.lower().replace(" ", "").replace(".", "")[:18].replace("&", "") + ".com"

    msg = EmailMessage()
    msg["From"] = f"{person} <{slug}@{domain}>"
    msg["To"] = "sales@example-crystal.com"
    msg["Subject"] = case.subject
    base = datetime(2026, 11, 20, 9, 0, tzinfo=timezone.utc)
    msg["Date"] = format_datetime(base + timedelta(hours=index * 7))
    msg["Message-ID"] = f"<{case.id}.{index}@mail.example.com>"
    msg.set_content(case.body)
    return msg.as_bytes()


def main() -> None:
    SAMPLES.mkdir(parents=True, exist_ok=True)
    cases = build_cases()

    for i, case in enumerate(cases):
        (SAMPLES / case.filename).write_bytes(render_eml(case, i))

    with LABELS.open("w", encoding="utf-8") as fh:
        for case in cases:
            row = asdict(case)
            row.pop("body")
            row.pop("subject")
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    dist: dict[str, int] = {}
    for c in cases:
        dist[c.type] = dist.get(c.type, 0) + 1
    print(f"生成 {len(cases)} 封样本 -> {SAMPLES}")
    print(f"标注 -> {LABELS}")
    print("类型分布:", dict(sorted(dist.items())))


if __name__ == "__main__":
    main()
