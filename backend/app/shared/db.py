"""SQLite 基座（C 原始连接 + B SQLAlchemy 共库，契约 6 / 9.3）。

合并自 C 版与 B 交付包版：
- 全项目只有一个数据库文件（settings.DB_PATH，可被 DATABASE_URL 覆盖）；
- C 域表由 SCHEMA 原始 DDL 建；B 交易域表与 audit_events 由 ORM create_all 建；
- WAL + busy_timeout=5000 + foreign_keys：uvicorn --workers 1（契约 9.3）；
- C 用 connect()/q1()/qa() 原始连接；B service 层用 session_scope()/get_db_session()。
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings

# backend/app/shared/db.py -> parents[0]=shared [1]=app [2]=backend [3]=repo
REPO_ROOT = Path(__file__).resolve().parents[3]

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'user' CHECK(role IN ('user','agent','operator')),
  agent_id TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  plate TEXT, vin TEXT, title TEXT,
  stage TEXT NOT NULL DEFAULT 'collect_info',
  stage_history TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'active'
    CHECK(status IN ('active','handoff','closed','cancelled','archived')),
  collected_fields TEXT NOT NULL DEFAULT '{}',
  is_batch INTEGER NOT NULL DEFAULT 0,
  batch_id TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id, updated_at);
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT, msg_type TEXT NOT NULL DEFAULT 'text',
  meta TEXT NOT NULL DEFAULT '{}',
  request_id TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE TABLE IF NOT EXISTS files(
  id TEXT PRIMARY KEY,
  session_id TEXT, kind TEXT, path TEXT NOT NULL,
  mime TEXT, size INTEGER, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ocr_records(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT, file_id TEXT, doc_type TEXT, provider TEXT,
  success INTEGER, result_json TEXT, confidence REAL, duration_ms INTEGER,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handoffs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  reason_code INTEGER, reason_text TEXT,
  status TEXT NOT NULL DEFAULT 'waiting' CHECK(status IN ('waiting','active','closed')),
  operator_id INTEGER, resolution TEXT,
  created_at TEXT NOT NULL, closed_at TEXT
);
CREATE TABLE IF NOT EXISTS batches(
  id TEXT PRIMARY KEY,
  agent_id INTEGER NOT NULL,
  filename TEXT, total INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'processing',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS batch_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  batch_id TEXT NOT NULL, row_no INTEGER,
  session_id TEXT, plate TEXT, vin TEXT,
  owner_name TEXT, owner_id_no TEXT, phone TEXT,
  use_nature TEXT, brand_model TEXT,
  plan_text TEXT, insurer_text TEXT, start_date TEXT,
  status TEXT NOT NULL DEFAULT 'pending', invalid_reason TEXT, stage TEXT
);
CREATE TABLE IF NOT EXISTS knowledge_terms(
  id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT DEFAULT 'coverage',
  colloquial TEXT, standard TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS insurers_alias(
  id INTEGER PRIMARY KEY AUTOINCREMENT, alias TEXT, full_name TEXT);
CREATE TABLE IF NOT EXISTS scenes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, scene_key TEXT, colloquial TEXT, guidance TEXT);
CREATE TABLE IF NOT EXISTS field_rules(
  id INTEGER PRIMARY KEY AUTOINCREMENT, rule_key TEXT, content TEXT);
CREATE TABLE IF NOT EXISTS scripts_cp(
  id INTEGER PRIMARY KEY AUTOINCREMENT, cp_id TEXT, intent TEXT, secrecy TEXT,
  ask TEXT, followup TEXT, std_answer TEXT, forbidden TEXT,
  handoff_cond TEXT, adversarial TEXT
);
"""


# --------------------------------------------------------------------------- #
# C 原始连接助手
# --------------------------------------------------------------------------- #
def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = Path(db_path or settings.DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    # check_same_thread=False：FastAPI 同步依赖在线程池建连接、async 端点在事件循环线程
    # 使用同一 conn（顺序访问、请求级独占），WAL+busy_timeout 见契约 9.3
    conn = sqlite3.connect(str(path), timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()
    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def get_db():
    """FastAPI 依赖：请求级原始连接（C 路由用）。"""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def q1(conn, sql, params=()) -> sqlite3.Row | None:
    return conn.execute(sql, params).fetchone()


def qa(conn, sql, params=()) -> list[sqlite3.Row]:
    return conn.execute(sql, params).fetchall()


def row_dict(row) -> dict | None:
    return dict(row) if row is not None else None


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


# --------------------------------------------------------------------------- #
# B SQLAlchemy 层（同一数据库文件）
# --------------------------------------------------------------------------- #
class Base(DeclarativeBase):
    """全项目唯一 ORM 基类。"""


_engine: Optional[Engine] = None


def _database_url() -> str:
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        return url
    db_path = Path(settings.DB_PATH)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{db_path.as_posix()}"


def _create_engine() -> Engine:
    url = _database_url()
    kwargs: dict = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    eng = create_engine(url, **kwargs)

    if url.startswith("sqlite"):

        @event.listens_for(eng, "connect")
        def _set_sqlite_pragma(dbapi_conn, _record):  # noqa: ANN001
            cur = dbapi_conn.cursor()
            try:
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA busy_timeout=5000")
                cur.execute("PRAGMA foreign_keys=ON")
                cur.execute("PRAGMA synchronous=NORMAL")
            finally:
                cur.close()

    return eng


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = _create_engine()
    return _engine


def reset_engine() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


def new_session() -> Session:
    factory = sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False, future=True)
    return factory()


@contextmanager
def session_scope() -> Iterator[Session]:
    """事务边界：正常提交，异常回滚（B service 层 / 门面用）。"""
    db = new_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_db_session() -> Iterator[Session]:
    """FastAPI 依赖：ORM Session（B 路由用；原名 get_db，合并后让位给原始连接版）。"""
    db = new_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def create_all(*tables) -> None:  # noqa: ANN002
    Base.metadata.create_all(bind=get_engine(), tables=list(tables) or None, checkfirst=True)
