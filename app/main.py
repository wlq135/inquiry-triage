"""审批台。模型负责分诊和起草，人负责按那个按钮。

刻意做成最小页面：这个项目要证明的是状态机和审计，
不是一个好看的界面。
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
            "audit": one("SELECT COUNT(*) FROM audit_log"),
            "queued_tasks": queue.pending_count(conn),
        }
    finally:
        conn.close()


@app.get("/api/drafts")
def pending_drafts() -> list[dict]:
    return _rows(
        """SELECT d.id AS draft_id, d.body, d.status, t.type, t.priority, t.confidence,
                  t.product, t.quantity, t.delivery_date, t.country, t.needs_human,
                  t.decision_path, m.subject, m.mail_from
             FROM drafts d
             JOIN tickets t ON t.id = d.ticket_id
             JOIN messages m ON m.id = t.message_id
            WHERE d.status = 'pending'
            ORDER BY CASE t.priority WHEN 'p1' THEN 1 WHEN 'p2' THEN 2 ELSE 3 END, d.id"""
    )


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
