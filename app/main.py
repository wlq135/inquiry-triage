"""审批台。模型负责分诊和起草，人负责按那个按钮。

界面要证明的东西和状态机一致：每条草稿处在哪个状态、谁把它推到下一步、
为什么被驳回。因此列表接口不只返回 pending，而是任意状态都能查，
并带上该条草稿的完整状态变更轨迹。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import approval, queue
from .db import get_conn, init_db

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"

app = FastAPI(title="Inquiry Triage")
init_db()

VALID_STATUS = {"pending", "approved", "rejected", "sent", "all"}


class Decision(BaseModel):
    actor: str = "sales.lead"
    reason: str | None = None


def _rows(sql: str, params: tuple = ()) -> list[dict]:
    conn = get_conn()
    try:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]
    finally:
        conn.close()


@app.get("/api/stats")
def stats() -> dict:
    conn = get_conn()
    try:
        one = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        return {
            "messages": one("SELECT COUNT(*) FROM messages"),
            "tickets": one("SELECT COUNT(*) FROM tickets"),
            "pending_drafts": one("SELECT COUNT(*) FROM drafts WHERE status='pending'"),
            "approved": one("SELECT COUNT(*) FROM drafts WHERE status='approved'"),
            "rejected": one("SELECT COUNT(*) FROM drafts WHERE status='rejected'"),
            "sent": one("SELECT COUNT(*) FROM outbox WHERE state='sent'"),
            "queued_outbox": one("SELECT COUNT(*) FROM outbox WHERE state='queued'"),
            "audit": one("SELECT COUNT(*) FROM audit_log"),
            "needs_human": one("SELECT COUNT(*) FROM tickets WHERE needs_human=1"),
            "queued_tasks": queue.pending_count(conn),
        }
    finally:
        conn.close()


@app.get("/api/drafts")
def list_drafts(status: str = "pending", limit: int = 300) -> list[dict]:
    """按状态取草稿。status=all 返回全部，用于回看已经处理过的工单。"""
    if status not in VALID_STATUS:
        raise HTTPException(status_code=400, detail=f"status 必须是 {sorted(VALID_STATUS)} 之一")

    if status == "all":
        where, params = "", ()
    elif status == "sent":
        where = "WHERE EXISTS (SELECT 1 FROM outbox o WHERE o.draft_id = d.id AND o.state = 'sent')"
        params = ()
    else:
        where = "WHERE d.status = ?"
        params = (status,)

    rows = _rows(
        f"""SELECT d.id AS draft_id, d.body, d.line_items, d.status,
                   d.created_at AS draft_created_at,
                   t.type, t.priority, t.confidence, t.product, t.quantity, t.delivery_date,
                   t.country, t.needs_human, t.decision_path, t.latency_ms, t.model,
                   m.subject, m.mail_from, m.received_at,
                   o.id AS outbox_id, o.state AS outbox_state, o.attempts AS outbox_attempts,
                   o.last_error AS outbox_error
              FROM drafts d
              JOIN tickets t ON t.id = d.ticket_id
              JOIN messages m ON m.id = t.message_id
              LEFT JOIN outbox o ON o.draft_id = d.id
              {where}
             ORDER BY CASE t.priority WHEN 'p1' THEN 1 WHEN 'p2' THEN 2 ELSE 3 END,
                      d.id DESC
             LIMIT ?""",
        params + (limit,),
    )

    trails = _trails([int(r["draft_id"]) for r in rows])
    for row in rows:
        row["trail"] = trails.get(int(row["draft_id"]), [])
    return rows


def _trails(draft_ids: list[int]) -> dict[int, list[dict]]:
    """一次取回这批草稿的全部状态变更，避免逐条查询。

    轨迹起点是草稿创建（分诊写入），终点可能落在 outbox 队列上，
    因此 entity='outbox' 的记录要按 outbox.id 映射回 draft_id 才能合并。
    """
    if not draft_ids:
        return {}

    marks = ",".join("?" * len(draft_ids))
    out: dict[int, list[dict]] = {i: [] for i in draft_ids}

    conn = get_conn()
    try:
        rows = conn.execute(
            f"""SELECT entity_id, from_state, to_state, actor, detail, created_at, id
                  FROM audit_log
                 WHERE entity = 'draft' AND entity_id IN ({marks})
                 ORDER BY id""",
            draft_ids,
        ).fetchall()
        for r in rows:
            out[int(r["entity_id"])].append(
                {
                    "to_state": r["to_state"],
                    "from_state": r["from_state"],
                    "actor": r["actor"],
                    "at": r["created_at"],
                    "detail": r["detail"],
                    "seq": int(r["id"]),
                }
            )

        boxes = conn.execute(
            f"SELECT id, draft_id FROM outbox WHERE draft_id IN ({marks})", draft_ids
        ).fetchall()
        if boxes:
            box_map = {int(b["id"]): int(b["draft_id"]) for b in boxes}
            bmarks = ",".join("?" * len(box_map))
            for r in conn.execute(
                f"""SELECT entity_id, from_state, to_state, actor, detail, created_at, id
                      FROM audit_log
                     WHERE entity = 'outbox' AND entity_id IN ({bmarks})
                     ORDER BY id""",
                list(box_map),
            ).fetchall():
                draft_id = box_map[int(r["entity_id"])]
                out[draft_id].append(
                    {
                        "to_state": r["to_state"],
                        "from_state": r["from_state"],
                        "actor": r["actor"],
                        "at": r["created_at"],
                        "detail": r["detail"],
                        "seq": int(r["id"]),
                    }
                )
    finally:
        conn.close()

    for draft_id in out:
        out[draft_id].sort(key=lambda t: t["seq"])
    return out


@app.get("/api/tickets")
def tickets(limit: int = 80) -> list[dict]:
    return _rows(
        """SELECT t.id, t.type, t.priority, t.confidence, t.needs_human, t.decision_path,
                  t.latency_ms, t.product, t.quantity, t.country, m.subject
             FROM tickets t JOIN messages m ON m.id = t.message_id
            ORDER BY t.id DESC LIMIT ?""",
        (limit,),
    )


@app.get("/api/audit")
def audit(entity: str, entity_id: int) -> list[dict]:
    return _rows(
        "SELECT * FROM audit_log WHERE entity = ? AND entity_id = ? ORDER BY id",
        (entity, entity_id),
    )


@app.post("/api/drafts/{draft_id}/approve")
def approve(draft_id: int, body: Decision) -> JSONResponse:
    conn = get_conn()
    try:
        approval.approve(conn, draft_id, body.actor, body.reason)
        outbox_id = approval.enqueue(conn, draft_id)
        return JSONResponse({"ok": True, "outbox_id": outbox_id})
    except (LookupError, approval.StateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        conn.close()


@app.post("/api/drafts/{draft_id}/reject")
def reject(draft_id: int, body: Decision) -> JSONResponse:
    conn = get_conn()
    try:
        approval.reject(conn, draft_id, body.actor, body.reason or "no reason")
        return JSONResponse({"ok": True})
    except (LookupError, approval.StateError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    finally:
        conn.close()


app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")
