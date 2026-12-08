"""审批状态机与外发队列。

两条硬约束：
1. 只有 status='approved' 的草稿可以进入 outbox；带审批的 SQL 条件更新，
   并发下也不会出现「刚被驳回就发出」。
2. outbox 以 draft_id 唯一索引 + idempotency_key 双重约束，
   重试只增加 attempts，不会产生第二次外发。
"""

from __future__ import annotations

import sqlite3

from . import audit
from .db import tx


class StateError(RuntimeError):
    pass


def approve(conn: sqlite3.Connection, draft_id: int, actor: str, reason: str | None = None) -> None:
    with tx(conn):
        row = conn.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        if row is None:
            raise LookupError(f"draft {draft_id} 不存在")
        if row["status"] != "pending":
            raise StateError(f"draft {draft_id} 当前状态是 {row['status']}，不能审批")

        conn.execute(
            "UPDATE drafts SET status = 'approved', updated_at = datetime('now') WHERE id = ?",
            (draft_id,),
        )
        conn.execute(
            "INSERT INTO approvals(draft_id, actor, decision, reason) VALUES (?, ?, 'approve', ?)",
            (draft_id, actor, reason),
        )
        audit.append(conn, "draft", draft_id, "approved", actor, "pending", {"reason": reason})


def reject(conn: sqlite3.Connection, draft_id: int, actor: str, reason: str) -> None:
    with tx(conn):
        row = conn.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        if row is None:
            raise LookupError(f"draft {draft_id} 不存在")
        if row["status"] != "pending":
            raise StateError(f"draft {draft_id} 当前状态是 {row['status']}，不能驳回")

        conn.execute(
            "UPDATE drafts SET status = 'rejected', updated_at = datetime('now') WHERE id = ?",
            (draft_id,),
        )
        conn.execute(
            "INSERT INTO approvals(draft_id, actor, decision, reason) VALUES (?, ?, 'reject', ?)",
            (draft_id, actor, reason),
        )
        audit.append(conn, "draft", draft_id, "rejected", actor, "pending", {"reason": reason})


def enqueue(conn: sqlite3.Connection, draft_id: int) -> int:
    """把已批准草稿放入外发队列。未批准会直接抛错，这是刻意的。"""
    with tx(conn):
        row = conn.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        if row is None:
            raise LookupError(f"draft {draft_id} 不存在")
        if row["status"] != "approved":
            raise StateError(f"draft {draft_id} 未批准（{row['status']}），不能外发")

        key = f"draft-{draft_id}"
        cur = conn.execute(
            "INSERT INTO outbox(draft_id, state, idempotency_key) VALUES (?, 'queued', ?)"
            " ON CONFLICT(draft_id) DO NOTHING",
            (draft_id, key),
        )
        if cur.rowcount == 0:
            existing = conn.execute("SELECT id FROM outbox WHERE draft_id = ?", (draft_id,)).fetchone()
            return int(existing["id"])

        outbox_id = int(cur.lastrowid)
        audit.append(conn, "outbox", outbox_id, "queued", "system", None, {"draft_id": draft_id})
        return outbox_id


def send_pending(conn: sqlite3.Connection, sender, max_attempts: int = 3) -> dict[str, int]:
    """模拟发送。sender 是一个可注入的函数，生产环境换成 SMTP 客户端。"""
    stats = {"sent": 0, "retry": 0, "dead": 0}
    rows = conn.execute(
        "SELECT o.id, o.draft_id, o.attempts FROM outbox o WHERE o.state = 'queued' ORDER BY o.id"
    ).fetchall()

    for row in rows:
        draft_id = int(row["draft_id"])
        one = conn.execute("SELECT status FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        if one is None or one["status"] != "approved":
            # 审批后被撤回的情况，直接作废，不发送
            with tx(conn):
                conn.execute("UPDATE outbox SET state = 'dead', last_error = 'draft not approved' WHERE id = ?", (row["id"],))
                audit.append(conn, "outbox", int(row["id"]), "dead", "system", "queued", {"reason": "draft not approved"})
            stats["dead"] += 1
            continue

        try:
            sender(draft_id)
        except Exception as exc:  # noqa: BLE001
            attempts = int(row["attempts"]) + 1
            state = "dead" if attempts >= max_attempts else "queued"
            with tx(conn):
                conn.execute(
                    "UPDATE outbox SET attempts = ?, state = ?, last_error = ?, updated_at = datetime('now') WHERE id = ?",
                    (attempts, state, str(exc)[:500], row["id"]),
                )
                audit.append(conn, "outbox", int(row["id"]), state, "system", "queued", {"error": str(exc)[:300]})
            stats["dead" if state == "dead" else "retry"] += 1
            continue

        with tx(conn):
            conn.execute(
                "UPDATE outbox SET attempts = attempts + 1, state = 'sent', updated_at = datetime('now') WHERE id = ?",
                (row["id"],),
            )
            conn.execute(
                "UPDATE drafts SET status = 'sent', updated_at = datetime('now') WHERE id = ?", (draft_id,)
            )
            audit.append(conn, "outbox", int(row["id"]), "sent", "system", "queued", {"draft_id": draft_id})
        stats["sent"] += 1

    return stats
