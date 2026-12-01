"""SQLite 测试夹具：用等价 DDL 与方言适配层驱动真实服务层代码。

生产环境使用 PostgreSQL（见 migrations/002_inspection.sql），行级锁、
FOR UPDATE SKIP LOCKED、部分唯一索引由 PG 保证。SQLite 仅用于在无
PG 服务端的环境里验证业务状态机、幂等与加权估算的端到端行为，
并发用全库写锁（BEGIN IMMEDIATE）模拟串行化。
"""
from __future__ import annotations

import os
import re
import sys
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import pytest

# 应用启动时校验 JWT_SECRET 长度，测试在导入 src 前预置。
os.environ.setdefault("JWT_SECRET", "test-secret-key-with-at-least-32-characters-xxxx")

# 让 tests 包可以 import src.*
BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


def q(sql: str) -> str:
    """psycopg 的 %s 占位符与 PG 专有语法转换为 sqlite 可执行的方言。"""
    translated = sql.replace("%s", "?")
    translated = re.sub(r"\s+FOR\s+UPDATE(?:\s+OF\s+\w+)?(?:\s+SKIP\s+LOCKED)?",
                        "", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\s+SKIP\s+LOCKED", "", translated, flags=re.IGNORECASE)
    translated = re.sub(r"\bnow\(\)", "datetime('now')", translated, flags=re.IGNORECASE)
    return translated


class SQLiteConn:
    def __init__(self, raw, lock):
        self.raw = raw
        self._lock = lock
        self._tx = None

    def execute(self, sql, params=()):
        with self._lock:
            cur = self.raw.execute(q(sql), tuple(_adapt(value) for value in params))
        return SQLiteCursor(cur)

    def executemany(self, sql, seq):
        with self._lock:
            return self.raw.executemany(
                q(sql), [tuple(_adapt(value) for value in p) for p in seq])

    def transaction(self):
        # 全库写锁串行化并发事务，模拟 PG 行锁 FOR UPDATE 的先入账语义。
        self._lock.acquire()
        self.raw.execute("BEGIN IMMEDIATE")
        return _Tx(self)

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()


class _Tx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.conn.raw.commit()
            else:
                self.conn.raw.rollback()
        finally:
            self.conn._lock.release()
        return False


class SQLiteCursor:
    def __init__(self, cur):
        self.cur = cur

    def fetchone(self):
        row = self.cur.fetchone()
        return _row(row, self.cur) if row is not None else None

    def fetchall(self):
        cols = [d[0] for d in self.cur.description] if self.cur.description else []
        return [{c: _convert(v) for c, v in zip(cols, row)} for row in self.cur.fetchall()]


def _row(row, cur):
    cols = [d[0] for d in cur.description]
    return {c: _convert(v) for c, v in zip(cols, row)}


def _adapt(value):
    if value.__class__.__name__ == "UUID" or isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if value.__class__.__name__ in {"_Jsonb", "Jsonb"}:
        import json
        payload = getattr(value, "obj", None)
        if payload is None:
            payload = getattr(value, "value", None)
        return json.dumps(payload, ensure_ascii=False, default=str)
    if isinstance(value, (dict, list)):
        import json
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _convert(value):
    if isinstance(value, str) and len(value) == 36 and value.count("-") == 4:
        try:
            return uuid.UUID(value)
        except ValueError:
            pass
    return value


class FakePool:
    def __init__(self):
        import sqlite3
        # isolation_level=None：关闭驱动隐式事务，由 SQLiteConn.transaction() 显式管理。
        self.raw = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
        self.raw.row_factory = sqlite3.Row
        # 单连接跨线程共享，用可重入锁把所有写事务串行化（模拟 PG 行锁）。
        self.lock = threading.RLock()

    def open(self, wait=True):
        return None

    def close(self):
        return None

    @contextmanager
    def connection(self):
        conn = SQLiteConn(self.raw, self.lock)
        try:
            yield conn
        finally:
            pass


SCHEMA = """
CREATE TABLE users (
    id text PRIMARY KEY, username text NOT NULL UNIQUE, role text NOT NULL,
    active integer NOT NULL DEFAULT 1, password_hash text NOT NULL
);
CREATE TABLE inspection_shifts (
    id text PRIMARY KEY, shift_date text NOT NULL UNIQUE, capacity integer NOT NULL,
    rng_seed integer NOT NULL, status text NOT NULL DEFAULT 'open',
    manifest text NOT NULL, opened_by text NOT NULL,
    opened_at text NOT NULL DEFAULT (datetime('now')), closed_at text
);
CREATE TABLE inspection_boxes (
    shift_id text NOT NULL, box_id text NOT NULL, population integer NOT NULL,
    sample_size integer NOT NULL, inclusion_probability real NOT NULL,
    PRIMARY KEY (shift_id, box_id)
);
CREATE TABLE inspection_slips (
    id text PRIMARY KEY, shift_id text NOT NULL, box_id text NOT NULL,
    slip_code text NOT NULL, sample_index integer NOT NULL,
    inclusion_probability real NOT NULL, state text NOT NULL,
    outcome text, unreached_reason text, attempts integer NOT NULL DEFAULT 0,
    bump_count integer NOT NULL DEFAULT 0, current_seat integer,
    dial_confirmed_at text, verified_at text, created_at text NOT NULL DEFAULT (datetime('now')),
    UNIQUE (shift_id, box_id, sample_index), UNIQUE (shift_id, slip_code)
);
CREATE TABLE inspection_urgent_calls (
    id text PRIMARY KEY, shift_id text NOT NULL, urgent_key text NOT NULL,
    contact text NOT NULL, note text, current_seat integer,
    state text NOT NULL DEFAULT 'active', bumped_slip_id text,
    registered_by text NOT NULL, created_at text NOT NULL DEFAULT (datetime('now')),
    completed_at text, UNIQUE (shift_id, urgent_key)
);
CREATE TABLE inspection_seat_occupancy (
    shift_id text NOT NULL, seat_no integer NOT NULL, slip_id text, urgent_id text,
    marked integer NOT NULL DEFAULT 0, assigned_at text NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (shift_id, seat_no),
    CHECK ((slip_id IS NOT NULL) + (urgent_id IS NOT NULL) = 1)
);
CREATE TABLE audit_events (
    id integer PRIMARY KEY AUTOINCREMENT, actor_id text, action text NOT NULL,
    resource text NOT NULL, details text NOT NULL,
    created_at text NOT NULL DEFAULT (datetime('now'))
);
"""


@pytest.fixture
def wired(monkeypatch):
    import sqlite3

    from src import database
    from src.cache import client as redis_client
    from src.models import audit as audit_model

    pool = FakePool()
    pool.raw.executescript(SCHEMA)
    monkeypatch.setattr(database, "pool", pool)
    # 测试库已在内存中建好等价 DDL，短路 PG 迁移。
    monkeypatch.setattr(database, "migrate", lambda: None)
    # 服务层 `from src.database import pool` 后用 pool.connection()，
    # 模块属性替换即可生效。
    import src.services.inspection as service
    monkeypatch.setattr(service, "pool", pool, raising=False)

    # Redis 在测试环境不可用，桩掉健康检查与配额。
    monkeypatch.setattr(redis_client, "ping", lambda: True)
    monkeypatch.setattr(redis_client, "close", lambda: None)

    # psycopg 的 Jsonb 在 sqlite 下退化为普通 JSON 字符串。
    import psycopg.types.json as pg_json
    import json as _json

    class _Jsonb:
        def __init__(self, value):
            self.value = value

        def __conform__(self, proto):
            return _json.dumps(self.value, ensure_ascii=False, default=str)

    monkeypatch.setattr(pg_json, "Jsonb", _Jsonb)

    # Redis 配额桩：始终放行。
    class _FakeRedis:
        def ping(self):
            return True

        def eval(self, *args, **kwargs):
            return 1

    monkeypatch.setattr(redis_client, "eval", lambda *a, **k: 1)

    actor = uuid.uuid4()
    pool.raw.execute(
        "INSERT INTO users(id,username,role,password_hash) VALUES (?,?,?,?)",
        (str(actor), "analyst", "analyst", "x"),
    )
    reviewer = uuid.uuid4()
    pool.raw.execute(
        "INSERT INTO users(id,username,role,password_hash) VALUES (?,?,?,?)",
        (str(reviewer), "reviewer", "reviewer", "x"),
    )

    # audit.record 用 Jsonb，测试里替换为普通 dict 适配。
    def fake_record(conn, actor_id, action, resource, details):
        import json
        conn.execute(
            "INSERT INTO audit_events(actor_id, action, resource, details) VALUES (?,?,?,?)",
            (actor_id, action, str(resource), json.dumps(details, default=str)),
        )

    monkeypatch.setattr(audit_model, "record", fake_record)

    yield {
        "pool": pool, "actor": actor, "reviewer": reviewer,
        "service": service,
    }
