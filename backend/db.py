from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from backend.config import db_path

_SCHEMA = '''
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    display_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS yarn_lots (
    id INTEGER PRIMARY KEY,
    lot_code TEXT UNIQUE NOT NULL,
    color_name TEXT NOT NULL,
    fiber_blend TEXT NOT NULL,
    target_twist_cpm REAL NOT NULL,
    moisture_pct REAL NOT NULL,
    colorfast_pending INTEGER NOT NULL DEFAULT 1,
    archived INTEGER NOT NULL DEFAULT 0,
    sale_grade TEXT NOT NULL DEFAULT 'mass',
    upper_meters REAL,
    lower_meters REAL,
    meters_txn_id TEXT,
    vat_code TEXT,
    dye_case_closed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dye_timeline (
    id INTEGER PRIMARY KEY,
    lot_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    event_kind TEXT NOT NULL,
    title TEXT NOT NULL,
    detail TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    FOREIGN KEY (lot_id) REFERENCES yarn_lots(id)
);

CREATE TABLE IF NOT EXISTS vat_registry (
    vat_code TEXT PRIMARY KEY,
    capacity_kg REAL NOT NULL,
    valve_feedback_ok INTEGER NOT NULL DEFAULT 1,
    occupied_lot_id INTEGER,
  occupied_since TEXT
);

CREATE TABLE IF NOT EXISTS tension_readings (
    id INTEGER PRIMARY KEY,
    lot_id INTEGER NOT NULL,
    creel_side TEXT NOT NULL,
    reading_cn REAL,
    captured_at TEXT NOT NULL,
    shift_estimate_used INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS outbound_slips (
    id INTEGER PRIMARY KEY,
    lot_id INTEGER NOT NULL,
    slip_code TEXT UNIQUE NOT NULL,
    twist_printed INTEGER NOT NULL DEFAULT 0,
    twist_value REAL,
    dye_stamp_ok INTEGER NOT NULL DEFAULT 0,
    cone_stamp_ok INTEGER NOT NULL DEFAULT 0,
    signed_at TEXT,
    released INTEGER NOT NULL DEFAULT 0
);

-- yc_f07 同筒架双路抢挂筒：筒架台账
CREATE TABLE IF NOT EXISTS creels (
    creel_id TEXT PRIMARY KEY,
    label TEXT,
    created_at TEXT NOT NULL
);

-- yc_f07 筒架占位栏（口径甲互斥锁载体）：
-- 一个筒架同一时刻只有一个占位（creel_id 主键）；
-- 一只筒管全局只能占用一个筒架（cone_code 唯一）。
CREATE TABLE IF NOT EXISTS creel_occupancy (
    creel_id TEXT PRIMARY KEY,
    cone_code TEXT NOT NULL UNIQUE,
    route_side TEXT NOT NULL CHECK (route_side IN ('left','right')),
    hang_id INTEGER,
    locked_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- yc_f07 挂筒条：正式挂筒行（state='formal'）。
-- 口径甲下只有抢挂胜出、占位成功的一路写入；败者事务回滚、零增。
-- state='shadow' 为乙口径影子条预留，甲生产链路不产生。
CREATE TABLE IF NOT EXISTS cone_hangs (
    id INTEGER PRIMARY KEY,
    creel_id TEXT NOT NULL,
    cone_code TEXT NOT NULL,
    route_side TEXT NOT NULL CHECK (route_side IN ('left','right')),
    state TEXT NOT NULL DEFAULT 'formal' CHECK (state IN ('formal','shadow')),
    outcome TEXT NOT NULL DEFAULT 'won' CHECK (outcome IN ('won','lost','hung')),
    race_id TEXT,
    actor TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cone_hangs_creel_cone
    ON cone_hangs(creel_id, cone_code);
CREATE INDEX IF NOT EXISTS idx_cone_hangs_state ON cone_hangs(state);
'''


def _connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or db_path(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def session(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = _connect(path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def immediate_txn(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """口径甲专用：autocommit 连接上显式 ``BEGIN IMMEDIATE``。

    立即取得 SQLite 保留写锁，使同一筒架的并发抢挂在事务入口串行化；
    占位判定、挂筒行插入、占位栏写入全部落在同一事务内，任一冲突整体回滚。
    """
    conn = sqlite3.connect(
        path or db_path(),
        check_same_thread=False,
        timeout=10.0,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init_db(path: Path | None = None) -> None:
    with session(path) as conn:
        conn.executescript(_SCHEMA)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}
