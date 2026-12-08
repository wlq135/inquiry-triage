"""接入层：解析 .eml，内容哈希去重，落 messages 并入队。

幂等的关键在 content_hash 上的唯一索引：
重复投递同一封邮件不会产生第二条消息，也不会产生第二个任务。
"""

from __future__ import annotations

import email
import email.utils
import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy
from pathlib import Path

from . import audit
from .db import tx

WHITESPACE = re.compile(r"\s+")
TAGS = re.compile(r"<[^>]+>")


@dataclass
class ParsedMail:
    content_hash: str
    mail_from: str
    subject: str
    body: str
    received_at: str


def _normalize(text: str) -> str:
    return WHITESPACE.sub(" ", text).strip().lower()


def _strip_html(html: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I)
    return TAGS.sub(" ", text)


def parse_eml(path: Path) -> ParsedMail:
    raw = path.read_bytes()
    msg = email.message_from_bytes(raw, policy=policy.default)

    subject = str(msg.get("Subject", "")).strip()
    mail_from = str(msg.get("From", "")).strip()
    date_hdr = msg.get("Date")
    if date_hdr:
        try:
            dt = email.utils.parsedate_to_datetime(str(date_hdr))
            received_at = dt.astimezone(timezone.utc).isoformat(timespec="seconds")
        except (TypeError, ValueError):
            received_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    else:
        received_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    body_parts: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if part.get_content_disposition() == "attachment":
                continue
            if ctype == "text/plain":
                body_parts.append(str(part.get_content()))
            elif ctype == "text/html":
                body_parts.append(_strip_html(str(part.get_content())))
    else:
        content = msg.get_content()
        body_parts.append(_strip_html(str(content)) if msg.get_content_type() == "text/html" else str(content))

    body = "\n".join(p for p in body_parts if p.strip()).strip()

    # 哈希只取会影响判断的内容，不含投递时间和路径，否则重复投递无法去重
    digest = hashlib.sha256(
        "\x1f".join([_normalize(mail_from), _normalize(subject), _normalize(body)]).encode("utf-8")
    ).hexdigest()

    return ParsedMail(digest, mail_from, subject, body, received_at)


def import_message(conn: sqlite3.Connection, path: Path) -> tuple[int, bool]:
    """返回 (message_id, created)。created=False 表示命中去重。"""
    parsed = parse_eml(path)

    with tx(conn):
        existing = conn.execute(
            "SELECT id FROM messages WHERE content_hash = ?", (parsed.content_hash,)
        ).fetchone()
        if existing:
            return int(existing["id"]), False

        cur = conn.execute(
            "INSERT INTO messages(content_hash, source_path, mail_from, subject, body, received_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (
                parsed.content_hash,
                str(path),
                parsed.mail_from,
                parsed.subject,
                parsed.body,
                parsed.received_at,
            ),
        )
        message_id = int(cur.lastrowid)

        conn.execute(
            "INSERT INTO tasks(message_id, kind, state) VALUES (?, 'triage', 'pending')",
            (message_id,),
        )
        audit.append(conn, "message", message_id, "ingested", "ingest", None, {"path": str(path)})

    return message_id, True


def import_dir(conn: sqlite3.Connection, folder: Path) -> tuple[int, int]:
    created = 0
    duplicated = 0
    for path in sorted(folder.glob("*.eml")):
        _, is_new = import_message(conn, path)
        created += int(is_new)
        duplicated += int(not is_new)
    return created, duplicated
