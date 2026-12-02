"""gridclear-bugfix-02 · 测甲（写法甲：证书核验与放行记录捆同一事务）。

任务卡：编号 gridclear-bugfix-02，「证书过期主体禁过申报闸」。
夹具「证书过期仍过申报闸」：fixtures/certificates.json 中主体 GEN-EAST
（东部发电集团，名下 U-TH-01/U-TH-02/U-GAS-04）证书有效期至 2026-06-30，
在运行日 2026-12-02 已过期——修复前申报闸仍放行其曲线、正式放行仍写行。

甲写法契约（本文件钉死，先红后绿）：
1. ``POST /api/gates/cert-release`` 在**同一事务**内完成证书有效核验与
   ``gate_release_records`` 正式放行行写入；过期则事务失败回滚，
   正式放行无新行，且审计留痕（败方/拒放可查）。
2. 有效主体放行恰好产生一条 formal 放行行，带「过期放行互斥」键。
3. 申报曲线服务 ``POST /api/market/bids`` 对过期证书主体同样拒放曲线。
4. 角色分离：正式闸口放行仅 dispatcher；viewer/trader 不得执行。
"""
from __future__ import annotations

import sqlite3
import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
from app import app  # noqa: E402
from db import connect, init_db, now_iso  # noqa: E402


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "gc_b02_cert_gate.db")
    init_db()
    yield


def _auth(client: TestClient, user: str = "dispatcher", password: str = "grid123") -> dict:
    resp = client.post("/api/login", json={"username": user, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": "Bearer " + resp.json()["token"]}


def _first_period_id(client: TestClient, headers: dict) -> int:
    rows = client.get("/api/market/periods", headers=headers).json()["items"]
    assert rows, "种子时段缺失"
    return rows[0]["id"]


def _count(table: str, where: str = "", args: tuple = ()) -> int:
    """特性表在红灯阶段可能尚未建立，返回 -1 以便断言区分。"""
    try:
        with connect() as conn:
            return conn.execute(
                f"SELECT COUNT(*) AS c FROM {table} {where}", args
            ).fetchone()["c"]
    except sqlite3.OperationalError:
        return -1


def _load_cert_fixture() -> list[dict]:
    import json

    path = ROOT / "fixtures" / "certificates.json"
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 0. 夹具本身：必须存在「证书过期仍过申报闸」的过期主体
# ---------------------------------------------------------------------------

def test_cert_fixture_contains_expired_subject():
    rows = _load_cert_fixture()
    today = date.today()
    expired = [r for r in rows if date.fromisoformat(r["valid_to"]) < today]
    assert expired, "fixtures/certificates.json 必须至少有一个已过期证书主体（夹具：证书过期仍过申报闸）"
    east = next(r for r in rows if r["participant_key"] == "GEN-EAST")
    assert date.fromisoformat(east["valid_to"]) < today
    # GEN-EAST 名下确有机组（曲线归属），不是空主体
    units = json_load_units()
    assert any(u["owner_key"] == "GEN-EAST" for u in units)


def json_load_units() -> list[dict]:
    import json

    return json.loads((ROOT / "fixtures" / "generating_units.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. 甲写法核心：过期主体 → 事务失败、正式放行无新行
# ---------------------------------------------------------------------------

def test_jia_expired_subject_release_fails_and_no_formal_row():
    client = TestClient(app)
    headers = _auth(client)
    pid = _first_period_id(client, headers)

    before = _count(
        "gate_release_records",
        "WHERE period_id=? AND participant_key=?",
        (pid, "GEN-EAST"),
    )
    resp = client.post(
        "/api/gates/cert-release",
        headers=headers,
        json={"period_id": pid, "participant_key": "GEN-EAST"},
    )
    # 红灯时端点不存在 → 404；修复后必须是 409 证书过期拒放
    assert resp.status_code == 409, f"过期主体必须被甲写法硬拒，实际 {resp.status_code}: {resp.text}"
    detail = resp.json().get("detail", "")
    assert "证书" in str(detail), f"拒放原因必须点明证书，实际: {detail}"

    after = _count(
        "gate_release_records",
        "WHERE period_id=? AND participant_key=?",
        (pid, "GEN-EAST"),
    )
    assert after == 0, f"甲写法事务回滚后正式放行必须无新行，实际行数 {after}（红灯症状：过期主体仍写入正式放行行）"
    assert before in (0, -1)

    # 败方/拒放必须记痕到审计
    traces = _count("audit_logs", "WHERE action=?", ("证书过期拒放",))
    assert traces >= 1, "过期拒放必须在操作审计留痕"


def test_jia_missing_cert_subject_also_rejected_fail_closed():
    client = TestClient(app)
    headers = _auth(client)
    pid = _first_period_id(client, headers)
    # 主体存在但从未登记证书 → fail-closed：409 且正式放行无行
    with connect() as conn:
        conn.execute(
            """INSERT INTO participants(participant_key,participant_name,category,status,contact,created_at)
               VALUES (?,?,?,?,?,?)""",
            ("GHOST-NO-CERT", "无证主体", "发电", "在册", "", now_iso()),
        )
        conn.commit()
    resp = client.post(
        "/api/gates/cert-release",
        headers=headers,
        json={"period_id": pid, "participant_key": "GHOST-NO-CERT"},
    )
    assert resp.status_code == 409, resp.text
    assert "证书" in str(resp.json().get("detail", ""))
    assert _count(
        "gate_release_records", "WHERE participant_key=?", ("GHOST-NO-CERT",)
    ) == 0
    # 连主体都不存在 → 404（引用预检先于证书核验）
    resp2 = client.post(
        "/api/gates/cert-release",
        headers=headers,
        json={"period_id": pid, "participant_key": "NO-SUCH-KEY"},
    )
    assert resp2.status_code == 404


# ---------------------------------------------------------------------------
# 2. 甲写法正向：有效主体 → 同事务写入一条 formal 放行行 + 互斥键
# ---------------------------------------------------------------------------

def test_jia_valid_subject_release_writes_one_formal_row_with_mutex_key():
    client = TestClient(app)
    headers = _auth(client)
    pid = _first_period_id(client, headers)

    resp = client.post(
        "/api/gates/cert-release",
        headers=headers,
        json={"period_id": pid, "participant_key": "GEN-WIND"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["release_id"] > 0
    assert "过期放行互斥" in body["mutex_key"]

    with connect() as conn:
        rec = conn.execute(
            "SELECT * FROM gate_release_records WHERE id=?", (body["release_id"],)
        ).fetchone()
        assert rec is not None
        assert rec["release_kind"] == "formal"
        assert rec["participant_key"] == "GEN-WIND"
        assert rec["cert_no"]
        assert rec["mutex_key"] == body["mutex_key"]
        n = conn.execute(
            "SELECT COUNT(*) c FROM gate_release_records WHERE mutex_key=?",
            (body["mutex_key"],),
        ).fetchone()["c"]
        assert n == 1, "同一互斥键只允许一条正式放行行"
        audit_n = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action=?", ("证书核验放行",)
        ).fetchone()["c"]
    assert audit_n >= 1

    # 同键重复放行 → 互斥失败，仍只有一条正式行（败方记痕）
    again = client.post(
        "/api/gates/cert-release",
        headers=headers,
        json={"period_id": pid, "participant_key": "GEN-WIND"},
    )
    assert again.status_code == 409, again.text
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) c FROM gate_release_records WHERE mutex_key=?",
            (body["mutex_key"],),
        ).fetchone()["c"]
        loser = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action=?", ("过期放行互斥败方",)
        ).fetchone()["c"]
    assert n == 1
    assert loser >= 1


# ---------------------------------------------------------------------------
# 3. 申报曲线服务回看：过期证书主体的曲线提交必须被闸住
# ---------------------------------------------------------------------------

def test_curve_submission_for_expired_owner_blocked_but_valid_owner_ok():
    client = TestClient(app)
    disp = _auth(client)
    trader = _auth(client, "trader", "bid123")
    pid = _first_period_id(client, disp)

    # 过期主体 GEN-EAST 名下 U-TH-01，用专用段号 88 避免种子冲突
    bad = client.post(
        "/api/market/bids",
        headers=trader,
        json={
            "period_id": pid,
            "unit_code": "U-TH-01",
            "segment_no": 88,
            "price_yuan_mwh": 101.0,
            "quantity_mwh": 12.0,
        },
    )
    assert bad.status_code == 409, f"过期主体曲线必须被申报闸拒放: {bad.status_code} {bad.text}"
    assert "证书" in str(bad.json().get("detail", ""))
    with connect() as conn:
        dirty = conn.execute(
            "SELECT COUNT(*) c FROM bid_segments WHERE period_id=? AND unit_code='U-TH-01' AND segment_no=88",
            (pid,),
        ).fetchone()["c"]
    assert dirty == 0, "过期主体的脏曲线行不得落库"

    # 有效主体 GEN-WIND 名下 U-WD-03 同段号应正常
    ok = client.post(
        "/api/market/bids",
        headers=trader,
        json={
            "period_id": pid,
            "unit_code": "U-WD-03",
            "segment_no": 88,
            "price_yuan_mwh": 199.0,
            "quantity_mwh": 20.0,
        },
    )
    assert ok.status_code == 200, ok.text
    with connect() as conn:
        saved = conn.execute(
            "SELECT COUNT(*) c FROM bid_segments WHERE period_id=? AND unit_code='U-WD-03' AND segment_no=88",
            (pid,),
        ).fetchone()["c"]
    assert saved == 1


# ---------------------------------------------------------------------------
# 4. 多角色：正式放行仅 dispatcher；只读可看联查
# ---------------------------------------------------------------------------

def test_cert_release_role_separation():
    client = TestClient(app)
    pid = _first_period_id(client, _auth(client))
    viewer = _auth(client, "viewer", "view123")
    trader = _auth(client, "trader", "bid123")

    r_viewer = client.post(
        "/api/gates/cert-release", headers=viewer,
        json={"period_id": pid, "participant_key": "GEN-WIND"},
    )
    assert r_viewer.status_code == 403, r_viewer.text
    r_trader = client.post(
        "/api/gates/cert-release", headers=trader,
        json={"period_id": pid, "participant_key": "GEN-WIND"},
    )
    assert r_trader.status_code == 403, r_trader.text

    overview = client.get("/api/gates/overview", headers=viewer)
    assert overview.status_code == 200, overview.text
    assert overview.json()["items"]


def test_unknown_period_release_404():
    client = TestClient(app)
    headers = _auth(client)
    resp = client.post(
        "/api/gates/cert-release",
        headers=headers,
        json={"period_id": 999999, "participant_key": "GEN-WIND"},
    )
    assert resp.status_code == 404
