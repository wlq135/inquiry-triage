"""报价草稿生成。

刻意不调用模型：草稿是模板加结构化字段的确定性渲染。
模型只负责把非结构化变成结构化，写出来的东西必须可复现、可审计。
"""

from __future__ import annotations

import json
import sqlite3

from . import audit
from .db import tx

TEMPLATE = """Hi {customer},

Thanks for your inquiry about {product}.

{quantity_line} our indicative unit price is {unit_price}, {incoterm}.
Estimated lead time: {lead_time} from order confirmation.
{destination_line}Quotation valid for 30 days.

Please confirm the specification and quantity, and we will issue the formal PI.

Best regards,
{sales_name}
{customer_note}"""

# 只有询价和催单可以自动起草。投诉、售后、垃圾邮件一律不起草，
# 因为这几类要么涉及赔付判断，要么根本不需要回复。
DRAFTABLE = {"inquiry", "chase"}


def draftable(ticket_type: str) -> bool:
    return ticket_type in DRAFTABLE


def _unit_price(quantity: int) -> str:
    if quantity >= 5000:
        return "USD 1.85"
    if quantity >= 1000:
        return "USD 2.10"
    if quantity >= 300:
        return "USD 2.45"
    return "USD 2.90"


def _lead_time(quantity: int) -> str:
    return "25-30 days" if quantity >= 3000 else "18-22 days"


def create_draft(conn: sqlite3.Connection, ticket_id: int, sales_name: str = "Sales Team") -> int | None:
    ticket = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
    if ticket is None:
        raise LookupError(f"ticket {ticket_id} 不存在")
    if not draftable(ticket["type"]):
        return None

    existing = conn.execute(
        "SELECT id FROM drafts WHERE ticket_id = ? ORDER BY id DESC LIMIT 1", (ticket_id,)
    ).fetchone()
    if existing:
        return int(existing["id"])

    quantity = int(ticket["quantity"] or 0)
    quantity_line = f"For {quantity} units," if quantity else "For the quantity stated in your inquiry,"
    body = TEMPLATE.format(
        customer="Sir/Madam",
        product=ticket["product"] or "the items in your inquiry",
        quantity_line=quantity_line,
        unit_price=_unit_price(quantity) if quantity else "to be confirmed",
        incoterm="FOB Shenzhen",
        lead_time=_lead_time(quantity) if quantity else "to be confirmed",
        destination_line=f"Destination: {ticket['country']}\n" if ticket["country"] else "",
        sales_name=sales_name,
        customer_note="",
    ).strip()

    with tx(conn):
        cur = conn.execute(
            "INSERT INTO drafts(ticket_id, body, line_items, status) VALUES (?, ?, ?, 'pending')",
            (ticket_id, body, json.dumps([{"product": ticket["product"], "qty": quantity}], ensure_ascii=False)),
        )
        draft_id = int(cur.lastrowid)
        audit.append(conn, "draft", draft_id, "created", "draft", None, {"ticket_id": ticket_id})

    return draft_id
