"""审计日志：只追加，不更新，不删除。"""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def append(
    conn: sqlite3.Connection,
    entity: str,
    entity_id: int,
    to_state: str,
    actor: str,
    from_state: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        "INSERT INTO audit_log(entity, entity_id, from_state, to_state, actor, detail)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            entity,
            entity_id,
            from_state,
            to_state,
            actor,
            json.dumps(detail, ensure_ascii=False) if detail else None,
        ),
    )
