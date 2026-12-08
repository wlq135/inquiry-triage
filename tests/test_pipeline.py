from __future__ import annotations

import sqlite3
import shutil
from pathlib import Path

import pytest

from app import approval, drafts, queue
from app.db import connect, init_db
from app.ingest import import_message
from app.providers.fake import FakeProvider
from app.providers.replay import ReplayProvider
from app.triage import triage_analyze, triage_message

SAMPLES = Path(__file__).resolve().parent.parent / "data" / "samples"


@pytest.fixture()
def conn() -> sqlite3.Connection:
    base = Path(__file__).resolve().parent.parent / "data" / "_test"
    if base.exists():
        shutil.rmtree(base)
    base.mkdir(parents=True, exist_ok=True)
    db_path = base / "test.db"
    init_db(db_path)
    c = connect(db_path)
    yield c
    c.close()


def _first_sample() -> Path:
    files = sorted(SAMPLES.glob("*.eml"))
    assert files, "先运行 python -m app.seed"
    return files[0]


def test_import_is_idempotent(conn: sqlite3.Connection) -> None:
    path = _first_sample()
    first_id, created = import_message(conn, path)
    second_id, created_again = import_message(conn, path)

    assert created is True
    assert created_again is False
    assert first_id == second_id

    n = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    assert (n, tasks) == (1, 1)


def test_enqueue_requires_approval(conn: sqlite3.Connection) -> None:
    path = _first_sample()
    message_id, _ = import_message(conn, path)
    with conn:
        conn.execute(
            "INSERT INTO tickets(message_id, type, priority, confidence, decision_path) "
            "VALUES (?, 'inquiry', 'p2', 0.9, 'model')",
            (message_id,),
        )
    draft_id = drafts.create_draft(conn, 1)

    with pytest.raises(approval.StateError):
        approval.enqueue(conn, draft_id)

    approval.approve(conn, draft_id, "tester")
    outbox_id = approval.enqueue(conn, draft_id)
    again = approval.enqueue(conn, draft_id)
    assert outbox_id == again, "同一草稿重复入队不应产生第二条 outbox"


def test_send_retries_then_succeeds(conn: sqlite3.Connection) -> None:
    path = _first_sample()
    message_id, _ = import_message(conn, path)
    with conn:
        conn.execute(
            "INSERT INTO tickets(message_id, type, priority, confidence, decision_path) "
            "VALUES (?, 'inquiry', 'p2', 0.9, 'model')",
            (message_id,),
        )
    draft_id = drafts.create_draft(conn, 1)
    approval.approve(conn, draft_id, "tester")
    approval.enqueue(conn, draft_id)

    def flaky(_: int) -> None:
        raise RuntimeError("smtp 550")

    first = approval.send_pending(conn, flaky, max_attempts=3)
    assert first["retry"] == 1

    second = approval.send_pending(conn, lambda d: None, max_attempts=3)
    assert second["sent"] == 1

    sent = conn.execute("SELECT COUNT(*) FROM outbox WHERE state='sent'").fetchone()[0]
    assert sent == 1


def test_send_goes_dead_after_max_attempts(conn: sqlite3.Connection) -> None:
    path = _first_sample()
    message_id, _ = import_message(conn, path)
    with conn:
        conn.execute(
            "INSERT INTO tickets(message_id, type, priority, confidence, decision_path) "
            "VALUES (?, 'inquiry', 'p2', 0.9, 'model')",
            (message_id,),
        )
    draft_id = drafts.create_draft(conn, 1)
    approval.approve(conn, draft_id, "tester")
    approval.enqueue(conn, draft_id)

    def always_fail(_: int) -> None:
        raise RuntimeError("smtp 550")

    for _ in range(3):
        approval.send_pending(conn, always_fail, max_attempts=3)

    state = conn.execute("SELECT state FROM outbox").fetchone()[0]
    assert state == "dead"


async def test_invalid_model_output_falls_back_to_rules(conn: sqlite3.Connection) -> None:
    path = _first_sample()
    message_id, _ = import_message(conn, path)
    row = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()

    class AlwaysInvalid:
        name = "always-invalid"
        model = "invalid-v0"

        async def complete(self, system, user, key=None):
            from app.providers.base import Completion
            return Completion(text="{not json at all", tokens=10, model=self.model)

    provider = AlwaysInvalid()
    outcome = await triage_message(
        conn,
        message_id,
        provider,
        content_key=row["content_hash"],
        mail_from=row["mail_from"],
        subject=row["subject"],
        body=row["body"],
    )

    assert outcome.decision_path == "rules"
    assert outcome.needs_human is True
    assert outcome.confidence < 0.7


async def test_replay_miss_is_loud() -> None:
    base = Path(__file__).resolve().parent.parent / "data" / "_test_fixtures"
    base.mkdir(parents=True, exist_ok=True)
    provider = ReplayProvider(base)
    with pytest.raises(Exception):
        await triage_analyze(
            provider, "a@b.com", "subject", "body", content_key="missing", strict=True
        )


def test_queue_claim_is_atomic(conn: sqlite3.Connection) -> None:
    path = _first_sample()
    import_message(conn, path)
    task = queue.claim_task(conn)
    assert task is not None
    assert queue.claim_task(conn) is None, "同一任务不应被领取两次"
