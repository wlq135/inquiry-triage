"""本地任务队列。

用 SQLite 条件更新实现原子领取（UPDATE ... RETURNING），
不引入 Redis。这是刻意的取舍：单机吞吐足够，部署零依赖；
横向扩展时把 claim_task 换成 BullMQ 或 Celery 的 XREADGROUP/SQS 即可，
其余业务代码不动。
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass
class Task:
    id: int
    message_id: int
    attempts: int
    max_attempts: int


def claim_task(conn: sqlite3.Connection) -> Task | None:
    row = conn.execute(
        """
        UPDATE tasks
           SET state = 'running',
               attempts = attempts + 1,
               updated_at = datetime('now')
         WHERE id = (
               SELECT id FROM tasks
                WHERE state = 'pending'
                  AND available_at <= datetime('now')
                ORDER BY id
                LIMIT 1
         )
        RETURNING id, message_id, attempts, max_attempts
        """
    ).fetchone()
    if not row:
        return None
    return Task(
        id=int(row["id"]),
        message_id=int(row["message_id"]),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
    )


def complete(conn: sqlite3.Connection, task_id: int) -> None:
    conn.execute(
        "UPDATE tasks SET state = 'done', updated_at = datetime('now') WHERE id = ?",
        (task_id,),
    )


def fail(conn: sqlite3.Connection, task: Task, error: str) -> str:
    """返回落定后的状态：pending（待重试）或 dead（放弃）。"""
    if task.attempts >= task.max_attempts:
        conn.execute(
            "UPDATE tasks SET state = 'dead', last_error = ?, updated_at = datetime('now')"
            " WHERE id = ?",
            (error[:2000], task.id),
        )
        return "dead"

    backoff = min(60, 2 ** task.attempts)
    next_at = datetime.now(timezone.utc) + timedelta(seconds=backoff)
    conn.execute(
        "UPDATE tasks SET state = 'pending', last_error = ?, available_at = ?,"
        " updated_at = datetime('now') WHERE id = ?",
        (error[:2000], next_at.strftime("%Y-%m-%d %H:%M:%S"), task.id),
    )
    return "pending"


def pending_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM tasks WHERE state IN ('pending','running')").fetchone()
    return int(row["n"])
