"""SQLite 持久层：电力现货出清台。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from models import PRODUCT, SKELETON, STUB_MODULES, TABLES

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
# gridclear-bugfix-02：允许并发压迫脚本/测试把库指向临时文件
DB_PATH = Path(os.environ.get("GRIDCLEAR_DB_PATH", str(DATA / "gridclear.db")))
FIXTURES = ROOT / "fixtures"
FRONTEND = ROOT / "frontend"

PRODUCT_META: dict[str, Any] = {
    "product": PRODUCT,
    "skeleton": SKELETON,
    "tables": TABLES,
    "stubs": STUB_MODULES,
}


def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def sha_password(password: str) -> str:
    import hashlib

    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def now_iso() -> str:
    from datetime import datetime

    return datetime.now().isoformat(timespec="seconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  username TEXT PRIMARY KEY,
  password_sha TEXT NOT NULL,
  role TEXT NOT NULL,
  display_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_days(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  trade_date TEXT UNIQUE NOT NULL,
  market_status TEXT NOT NULL,
  bid_deadline TEXT NOT NULL,
  remark TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS delivery_periods(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  market_day_id INTEGER NOT NULL,
  period_code TEXT NOT NULL,
  hour_start TEXT NOT NULL,
  hour_end TEXT NOT NULL,
  demand_mwh REAL NOT NULL DEFAULT 0,
  gate_state TEXT NOT NULL DEFAULT 'open',
  UNIQUE(market_day_id, period_code),
  FOREIGN KEY(market_day_id) REFERENCES market_days(id)
);

CREATE TABLE IF NOT EXISTS participants(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  participant_key TEXT UNIQUE NOT NULL,
  participant_name TEXT NOT NULL,
  category TEXT NOT NULL,
  status TEXT NOT NULL,
  contact TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS generating_units(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  unit_code TEXT UNIQUE NOT NULL,
  unit_name TEXT NOT NULL,
  owner_key TEXT NOT NULL,
  fuel_type TEXT NOT NULL,
  rated_mw REAL NOT NULL,
  min_output_mw REAL NOT NULL,
  status TEXT NOT NULL,
  grid_node TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(owner_key) REFERENCES participants(participant_key)
);

CREATE TABLE IF NOT EXISTS bid_segments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id INTEGER NOT NULL,
  unit_code TEXT NOT NULL,
  segment_no INTEGER NOT NULL,
  price_yuan_mwh REAL NOT NULL,
  quantity_mwh REAL NOT NULL,
  bid_status TEXT NOT NULL DEFAULT 'submitted',
  submitted_by TEXT NOT NULL,
  submitted_at TEXT NOT NULL,
  UNIQUE(period_id, unit_code, segment_no),
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id),
  FOREIGN KEY(unit_code) REFERENCES generating_units(unit_code)
);

CREATE TABLE IF NOT EXISTS gate_states(
  period_id INTEGER PRIMARY KEY,
  state TEXT NOT NULL,
  closed_by TEXT,
  closed_at TEXT,
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id)
);

CREATE TABLE IF NOT EXISTS clearing_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id INTEGER NOT NULL,
  run_mode TEXT NOT NULL,
  marginal_price REAL,
  total_cleared_mwh REAL,
  runner TEXT NOT NULL,
  created_at TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id)
);

CREATE TABLE IF NOT EXISTS clearing_snapshots(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL,
  period_id INTEGER NOT NULL,
  snapshot_status TEXT NOT NULL,
  sealed_at TEXT,
  sealed_by TEXT,
  marginal_price REAL NOT NULL,
  total_cleared_mwh REAL NOT NULL,
  detail_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(run_id) REFERENCES clearing_runs(id),
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id)
);

CREATE TABLE IF NOT EXISTS settlement_entries(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id INTEGER NOT NULL,
  unit_code TEXT NOT NULL,
  energy_mwh REAL NOT NULL,
  price_yuan_mwh REAL NOT NULL,
  amount_yuan REAL NOT NULL,
  entry_kind TEXT NOT NULL,
  snapshot_id INTEGER,
  created_at TEXT NOT NULL,
  created_by TEXT NOT NULL,
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id),
  FOREIGN KEY(snapshot_id) REFERENCES clearing_snapshots(id)
);

CREATE TABLE IF NOT EXISTS congestion_locks(
  period_id INTEGER PRIMARY KEY,
  locked INTEGER NOT NULL DEFAULT 0,
  locked_by TEXT,
  locked_at TEXT,
  remark TEXT,
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id)
);

CREATE TABLE IF NOT EXISTS imbalance_assessments(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id INTEGER NOT NULL,
  assessed_mwh REAL NOT NULL,
  penalty_yuan REAL NOT NULL,
  assessment_kind TEXT NOT NULL,
  created_at TEXT NOT NULL,
  created_by TEXT NOT NULL,
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id)
);

CREATE TABLE IF NOT EXISTS audit_logs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT,
  detail_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS change_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT NOT NULL,
  row_id INTEGER NOT NULL,
  field_name TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  changed_by TEXT NOT NULL,
  changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS row_locks(
  lock_key TEXT PRIMARY KEY,
  holder TEXT NOT NULL,
  acquired_at TEXT NOT NULL,
  ttl_seconds INTEGER NOT NULL DEFAULT 300
);

-- gridclear-bugfix-02：市场主体交易证书（证书有效期栏的落库来源）
CREATE TABLE IF NOT EXISTS participant_certs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  participant_key TEXT NOT NULL UNIQUE,
  cert_no TEXT NOT NULL,
  valid_from TEXT NOT NULL,
  valid_to TEXT NOT NULL,
  issuer TEXT,
  updated_by TEXT,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(participant_key) REFERENCES participants(participant_key)
);

-- gridclear-bugfix-02 写法甲：申报闸正式放行记录。
-- 证书核验与本行写入捆同一事务；mutex_key 唯一约束保证「过期放行互斥」键下
-- 正式放行至多一行（败方不得写正式行）。
CREATE TABLE IF NOT EXISTS gate_release_records(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id INTEGER NOT NULL,
  participant_key TEXT NOT NULL,
  unit_code TEXT,
  cert_no TEXT NOT NULL,
  cert_valid_to TEXT NOT NULL,
  mutex_key TEXT NOT NULL UNIQUE,
  release_kind TEXT NOT NULL DEFAULT 'formal',
  actor TEXT NOT NULL,
  created_at TEXT NOT NULL,
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id),
  FOREIGN KEY(participant_key) REFERENCES participants(participant_key)
);

-- gridclear-bugfix-02 写法乙：过期放行意图影子拒放表。
-- 过期意图只进本表；正式放行表在补证升正前不增。
CREATE TABLE IF NOT EXISTS cert_reject_shadow(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  period_id INTEGER,
  participant_key TEXT NOT NULL,
  unit_code TEXT,
  intent_action TEXT NOT NULL DEFAULT 'curve_release',
  cert_no TEXT,
  cert_valid_to TEXT,
  reason TEXT NOT NULL,
  shadow_status TEXT NOT NULL DEFAULT 'pending',
  actor TEXT NOT NULL,
  detail_json TEXT,
  created_at TEXT NOT NULL,
  resolved_at TEXT,
  resolved_by TEXT,
  FOREIGN KEY(period_id) REFERENCES delivery_periods(id),
  FOREIGN KEY(participant_key) REFERENCES participants(participant_key)
);

-- gridclear-bugfix-02：「过期放行互斥」键段（独立键表，不与 row_locks 混用）
CREATE TABLE IF NOT EXISTS cert_gate_mutex(
  lock_key TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT '过期放行互斥',
  participant_key TEXT NOT NULL,
  period_id INTEGER,
  holder TEXT NOT NULL,
  acquired_at TEXT NOT NULL
);
"""


def write_audit(
    conn: sqlite3.Connection,
    actor: str,
    action: str,
    target: str,
    payload: dict | None = None,
) -> None:
    conn.execute(
        """INSERT INTO audit_logs(actor,action,target,detail_json,created_at)
           VALUES (?,?,?,?,?)""",
        (
            actor,
            action,
            target,
            json.dumps(payload or {}, ensure_ascii=False),
            now_iso(),
        ),
    )


def write_history(
    conn: sqlite3.Connection,
    table: str,
    row_id: int,
    field: str,
    old: Any,
    new: Any,
    actor: str,
) -> None:
    conn.execute(
        """INSERT INTO change_history(table_name,row_id,field_name,old_value,new_value,changed_by,changed_at)
           VALUES (?,?,?,?,?,?,?)""",
        (table, row_id, field, str(old), str(new), actor, now_iso()),
    )


def append_audit_trace(
    actor: str,
    action: str,
    target: str,
    payload: dict | None = None,
) -> None:
    """独立事务追加审计痕（用于甲写法业务事务回滚后的拒放/败方记痕）。"""
    with connect() as conn:
        write_audit(conn, actor, action, target, payload or {})
        conn.commit()


def _load_json(name: str) -> list | dict:
    path = FIXTURES / name
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def seed_users(conn: sqlite3.Connection) -> None:
    seeds = (
        ("dispatcher", "grid123", "dispatcher", "出清调度席"),
        ("trader", "bid123", "trader", "申报值班"),
        ("viewer", "view123", "viewer", "只读监察"),
    )
    for username, password, role, display in seeds:
        conn.execute(
            """INSERT OR IGNORE INTO users(username,password_sha,role,display_name)
               VALUES (?,?,?,?)""",
            (username, sha_password(password), role, display),
        )


def seed_market(conn: sqlite3.Connection) -> None:
    days = _load_json("market_days.json")
    for row in days:
        exists = conn.execute(
            "SELECT id FROM market_days WHERE trade_date=?", (row["trade_date"],)
        ).fetchone()
        if exists:
            continue
        conn.execute(
            """INSERT INTO market_days(trade_date,market_status,bid_deadline,remark,created_at)
               VALUES (?,?,?,?,?)""",
            (
                row["trade_date"],
                row.get("market_status", "申报中"),
                row["bid_deadline"],
                row.get("remark", ""),
                row.get("created_at", now_iso()),
            ),
        )
    periods = _load_json("delivery_periods.json")
    for row in periods:
        md = conn.execute(
            "SELECT id FROM market_days WHERE trade_date=?", (row["trade_date"],)
        ).fetchone()
        if not md:
            continue
        exists = conn.execute(
            "SELECT id FROM delivery_periods WHERE market_day_id=? AND period_code=?",
            (md["id"], row["period_code"]),
        ).fetchone()
        if exists:
            continue
        conn.execute(
            """INSERT INTO delivery_periods(market_day_id,period_code,hour_start,hour_end,demand_mwh,gate_state)
               VALUES (?,?,?,?,?,?)""",
            (
                md["id"],
                row["period_code"],
                row["hour_start"],
                row["hour_end"],
                float(row.get("demand_mwh", 0)),
                row.get("gate_state", "open"),
            ),
        )


def seed_participants_and_units(conn: sqlite3.Connection) -> None:
    for row in _load_json("participants.json"):
        conn.execute(
            """INSERT OR IGNORE INTO participants(participant_key,participant_name,category,status,contact,created_at)
               VALUES (?,?,?,?,?,?)""",
            (
                row["participant_key"],
                row["participant_name"],
                row["category"],
                row.get("status", "在册"),
                row.get("contact", ""),
                row.get("created_at", now_iso()),
            ),
        )
    for row in _load_json("generating_units.json"):
        conn.execute(
            """INSERT OR IGNORE INTO generating_units(unit_code,unit_name,owner_key,fuel_type,rated_mw,min_output_mw,status,grid_node,created_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                row["unit_code"],
                row["unit_name"],
                row["owner_key"],
                row["fuel_type"],
                float(row["rated_mw"]),
                float(row["min_output_mw"]),
                row.get("status", "运行"),
                row["grid_node"],
                row.get("created_at", now_iso()),
            ),
        )


def seed_certificates(conn: sqlite3.Connection) -> None:
    """gridclear-bugfix-02：主体证书有效期夹具（含过期主体 GEN-EAST）。"""
    for row in _load_json("certificates.json"):
        conn.execute(
            """INSERT OR IGNORE INTO participant_certs(participant_key,cert_no,valid_from,valid_to,issuer,updated_by,updated_at)
               VALUES (?,?,?,?,?,?,?)""",
            (
                row["participant_key"],
                row["cert_no"],
                row["valid_from"],
                row["valid_to"],
                row.get("issuer", ""),
                "seed",
                now_iso(),
            ),
        )


def seed_bids(conn: sqlite3.Connection) -> None:
    for row in _load_json("bid_segments.json"):
        per = conn.execute(
            """SELECT dp.id FROM delivery_periods dp
               JOIN market_days md ON md.id=dp.market_day_id
               WHERE md.trade_date=? AND dp.period_code=?""",
            (row["trade_date"], row["period_code"]),
        ).fetchone()
        if not per:
            continue
        conn.execute(
            """INSERT OR IGNORE INTO bid_segments(period_id,unit_code,segment_no,price_yuan_mwh,quantity_mwh,bid_status,submitted_by,submitted_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                per["id"],
                row["unit_code"],
                int(row["segment_no"]),
                float(row["price_yuan_mwh"]),
                float(row["quantity_mwh"]),
                row.get("bid_status", "submitted"),
                row.get("submitted_by", "trader"),
                row.get("submitted_at", now_iso()),
            ),
        )


def seed_gate_rows(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT id, gate_state FROM delivery_periods ORDER BY id"
    ).fetchall()
    for r in rows:
        conn.execute(
            "INSERT OR IGNORE INTO gate_states(period_id,state) VALUES (?,?)",
            (r["id"], r["gate_state"]),
        )
        conn.execute(
            "INSERT OR IGNORE INTO congestion_locks(period_id,locked) VALUES (?,0)",
            (r["id"],),
        )


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        seed_users(conn)
        seed_market(conn)
        seed_participants_and_units(conn)
        seed_certificates(conn)
        seed_bids(conn)
        seed_gate_rows(conn)
        conn.commit()


def dashboard_stats(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "market_days": conn.execute("SELECT COUNT(*) c FROM market_days").fetchone()["c"],
        "periods": conn.execute("SELECT COUNT(*) c FROM delivery_periods").fetchone()["c"],
        "units": conn.execute("SELECT COUNT(*) c FROM generating_units").fetchone()["c"],
        "bids": conn.execute("SELECT COUNT(*) c FROM bid_segments").fetchone()["c"],
        "clearings": conn.execute("SELECT COUNT(*) c FROM clearing_runs").fetchone()["c"],
        "snapshots": conn.execute("SELECT COUNT(*) c FROM clearing_snapshots").fetchone()["c"],
        "settlements_formal": conn.execute(
            "SELECT COUNT(*) c FROM settlement_entries WHERE entry_kind='formal'"
        ).fetchone()["c"],
        "meta": PRODUCT_META,
    }


def period_by_id(conn: sqlite3.Connection, period_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM delivery_periods WHERE id=?", (period_id,)
    ).fetchone()


def latest_snapshot_for_period(conn: sqlite3.Connection, period_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT * FROM clearing_snapshots WHERE period_id=?
           ORDER BY id DESC LIMIT 1""",
        (period_id,),
    ).fetchone()


def sealed_snapshot_for_period(conn: sqlite3.Connection, period_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT * FROM clearing_snapshots WHERE period_id=? AND snapshot_status='sealed'
           ORDER BY id DESC LIMIT 1""",
        (period_id,),
    ).fetchone()


def gate_is_closed(conn: sqlite3.Connection, period_id: int) -> bool:
    row = conn.execute(
        "SELECT state FROM gate_states WHERE period_id=?", (period_id,)
    ).fetchone()
    return bool(row and row["state"] == "closed")


def congestion_is_locked(conn: sqlite3.Connection, period_id: int) -> bool:
    # gridclear-bugfix-02 附带修复：锁状态判定曾被反转（locked==0 当作已锁），
    # 导致已锁当未锁、未锁当已锁。正确语义：locked=1 才是已锁定。
    row = conn.execute(
        "SELECT locked FROM congestion_locks WHERE period_id=?", (period_id,)
    ).fetchone()
    return bool(row and row["locked"] == 1)