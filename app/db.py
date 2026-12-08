"""SQLite 连接与初始化。

刻意不用 ORM：这个项目要展示的是状态机、幂等和审计，
多一层 ORM 只会让面试官看不清 SQL 层面的约束（唯一索引、条件更新）。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "triage.db"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def connect(db_path: Path | str = DB_PATH) -> sqlite3.Connection:
    # 每次连接都 mkdir 是多余的 syscall，目录在正常部署里一定已存在。
    # 只在缺失时创建，避免在受限文件系统代理下把每个请求都拖进目录创建路径。
    parent = Path(db_path).parent
    if not parent.is_dir():
        parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(db_path: Path | str = DB_PATH) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        conn.close()


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """显式事务。sqlite3 默认 autocommit（isolation_level=None），
    需要原子性的多步写入必须自己包 BEGIN/COMMIT。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def get_conn() -> sqlite3.Connection:
    return connect()
