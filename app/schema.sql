-- Inquiry Triage schema
-- 设计要点：
-- 1. messages.content_hash 唯一索引实现接入幂等
-- 2. tasks 用状态机 + available_at 实现可重试的本地队列（可替换为 BullMQ/Celery）
-- 3. drafts.status 状态机，未经 approved 不可出队
-- 4. approvals 与 audit_log 只追加，不更新不删除

PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS messages (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    content_hash  TEXT NOT NULL UNIQUE,
    source_path   TEXT NOT NULL,
    mail_from     TEXT NOT NULL,
    subject       TEXT NOT NULL,
    body          TEXT NOT NULL,
    received_at   TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tasks (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id    INTEGER NOT NULL REFERENCES messages(id),
    kind          TEXT NOT NULL DEFAULT 'triage',
    state         TEXT NOT NULL DEFAULT 'pending',   -- pending | running | done | failed | dead
    attempts      INTEGER NOT NULL DEFAULT 0,
    max_attempts  INTEGER NOT NULL DEFAULT 3,
    available_at  TEXT NOT NULL DEFAULT (datetime('now')),
    last_error    TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_tasks_ready ON tasks(state, available_at);

CREATE TABLE IF NOT EXISTS tickets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id    INTEGER NOT NULL UNIQUE REFERENCES messages(id),
    type          TEXT NOT NULL,                    -- inquiry | chase | complaint | after_sales | spam | unknown
    priority      TEXT NOT NULL,                    -- p1 | p2 | p3
    sla_due       TEXT,
    confidence    REAL NOT NULL DEFAULT 0,
    product       TEXT,
    quantity      INTEGER,
    delivery_date TEXT,
    country       TEXT,
    needs_human   INTEGER NOT NULL DEFAULT 0,
    decision_path TEXT NOT NULL,                    -- model | model_retry | rules | failed
    model         TEXT,
    prompt_ver    TEXT,
    latency_ms    INTEGER,
    tokens        INTEGER,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS drafts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id     INTEGER NOT NULL REFERENCES tickets(id),
    body          TEXT NOT NULL,
    line_items    TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'pending',  -- pending | approved | rejected | sent | dead
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS approvals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id      INTEGER NOT NULL REFERENCES drafts(id),
    actor         TEXT NOT NULL,
    decision      TEXT NOT NULL,                    -- approve | reject
    reason        TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS outbox (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id      INTEGER NOT NULL UNIQUE REFERENCES drafts(id),
    state         TEXT NOT NULL DEFAULT 'queued',   -- queued | sending | sent | dead
    attempts      INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    idempotency_key TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    entity        TEXT NOT NULL,
    entity_id     INTEGER NOT NULL,
    from_state    TEXT,
    to_state      TEXT NOT NULL,
    actor         TEXT NOT NULL,
    detail        TEXT,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_log(entity, entity_id);

CREATE TABLE IF NOT EXISTS eval_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_ver   TEXT NOT NULL,
    prompt_ver    TEXT NOT NULL,
    provider      TEXT NOT NULL,
    metrics_json  TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
