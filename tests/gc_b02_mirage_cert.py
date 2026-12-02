"""gridclear-bugfix-02 · 测乙（影子拒放 + 闸页证书联查，戳破「可报」海市蜃楼）。

红灯症状（任务卡原话）：「断言乙写法：申报闸页把过期主体显示成可报」
「失败测乙盯闸页可报假通」「证书栏假通与放行脏行分模块，禁单点救齐」。

本文件钉死：
1. 申报闸页数据源 ``GET /api/gates/overview`` 必须把**证书有效期栏**与
   **放行记录**联查：过期主体 ``cert_valid=False / reportable=False``，
   绝不能再出现「可报」假通；有效主体才 ``reportable=True``。
2. 机组主体服务 ``GET /api/market/participants`` 必须回带证书有效期字段。
3. 乙写法落库：过期放行意图进 ``cert_reject_shadow`` 影子拒放表，
   正式放行表 ``gate_release_records`` 在升正/补证前不增；
   dispatcher 补证（``/api/certificates/renew``）后，服务端在同一事务内
   原子记 ``证书过期拒放`` 审计并把影子行置为 rejection_audited。
4. 前端五页之一「申报闸页」必须是联查表格（源码级钉住证书列与绑定），
   禁止只改闸页角标；主体页必须有证书有效期栏。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
from app import app  # noqa: E402
from db import connect, init_db  # noqa: E402

FRONTEND = ROOT / "frontend"


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "gc_b02_mirage.db")
    init_db()
    yield


def _auth(client: TestClient, user: str = "dispatcher", password: str = "grid123") -> dict:
    resp = client.post("/api/login", json={"username": user, "password": password})
    assert resp.status_code == 200, resp.text
    return {"Authorization": "Bearer " + resp.json()["token"]}


def _first_period_id(client: TestClient, headers: dict) -> int:
    rows = client.get("/api/market/periods", headers=headers).json()["items"]
    return rows[0]["id"]


def _overview_rows(client: TestClient, headers: dict) -> list[dict]:
    resp = client.get("/api/gates/overview", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["items"]


def _row(rows: list[dict], pid: int, pkey: str) -> dict:
    matches = [r for r in rows if r["period_id"] == pid and r["participant_key"] == pkey]
    assert matches, f"联查结果缺少 period={pid} subject={pkey}: {[ (r['period_id'], r['participant_key']) for r in rows ]}"
    return matches[0]


# ---------------------------------------------------------------------------
# 1. 闸页联查：过期主体不得显示为可报（核心红灯断言）
# ---------------------------------------------------------------------------

def test_gate_overview_marks_expired_subject_not_reportable():
    client = TestClient(app)
    headers = _auth(client)
    pid = _first_period_id(client, headers)
    rows = _overview_rows(client, headers)

    expired = _row(rows, pid, "GEN-EAST")
    # 联查必须带证书有效期栏
    for field in ("cert_no", "cert_valid_from", "cert_valid_to", "cert_valid", "cert_expired"):
        assert field in expired, f"闸页联查缺少证书字段 {field}"
    assert expired["cert_expired"] is True, "夹具 GEN-EAST 证书应已过期"
    assert expired["cert_valid"] is False
    assert expired["reportable"] is False, (
        "红灯症状：申报闸页把过期主体显示成可报（reportable 必须为 False）"
    )
    # 放行记录联查字段必须存在（证书有效期栏与放行记录联查，不是孤立角标）
    assert "formal_release_count" in expired
    assert "latest_release_at" in expired

    valid = _row(rows, pid, "GEN-WIND")
    assert valid["cert_valid"] is True
    assert valid["reportable"] is True, "有效证书主体应可报"

    # 全表不得有任何过期主体被标成可报（假通清零）
    leaks = [r for r in rows if r.get("cert_expired") and r.get("reportable")]
    assert leaks == [], f"仍有过期主体假通: {[(r['participant_key'], r['period_id']) for r in leaks]}"


def test_participants_endpoint_carries_cert_validity_column():
    client = TestClient(app)
    headers = _auth(client)
    resp = client.get("/api/market/participants", headers=headers)
    assert resp.status_code == 200, resp.text
    by_key = {p["participant_key"]: p for p in resp.json()["items"]}
    east = by_key["GEN-EAST"]
    assert "cert_valid_to" in east, "机组主体服务的主体列表必须带证书有效期栏"
    assert east["cert_valid"] is False
    assert east["cert_expired"] is True
    wind = by_key["GEN-WIND"]
    assert wind["cert_valid"] is True


def test_certificates_endpoint_lists_fixture():
    client = TestClient(app)
    headers = _auth(client)
    resp = client.get("/api/certificates", headers=headers)
    assert resp.status_code == 200, resp.text
    keys = {c["participant_key"] for c in resp.json()["items"]}
    assert {"GEN-EAST", "GEN-WIND", "LOAD-CITY"} <= keys


# ---------------------------------------------------------------------------
# 2. 乙写法：过期意图进影子拒放表，正式放行不增；补证原子记拒放审计
# ---------------------------------------------------------------------------

def test_path_b_shadow_intent_and_atomic_reject_audit_after_renewal():
    client = TestClient(app)
    disp = _auth(client)
    trader = _auth(client, "trader", "bid123")
    viewer = _auth(client, "viewer", "view123")
    pid = _first_period_id(client, disp)

    # 角色：只读不能送意图；申报员可以送过期放行意图
    denied = client.post(
        "/api/gates/cert-intent", headers=viewer,
        json={"period_id": pid, "participant_key": "GEN-EAST"},
    )
    assert denied.status_code == 403, denied.text

    intent = client.post(
        "/api/gates/cert-intent", headers=trader,
        json={"period_id": pid, "participant_key": "GEN-EAST", "unit_code": "U-TH-01"},
    )
    assert intent.status_code == 200, intent.text
    body = intent.json()
    assert body["routed"] == "shadow_reject"
    assert body["shadow_id"] > 0
    assert body.get("formal_release_id") is None, "影子意图不得产生正式放行行"

    with connect() as conn:
        shadow = conn.execute(
            "SELECT * FROM cert_reject_shadow WHERE id=?", (body["shadow_id"],)
        ).fetchone()
        assert shadow is not None
        assert shadow["shadow_status"] == "pending"
        assert "cert_expired" in (shadow["reason"] or "")
        formal_n = conn.execute(
            "SELECT COUNT(*) c FROM gate_release_records WHERE participant_key='GEN-EAST'"
        ).fetchone()["c"]
    assert formal_n == 0, "乙写法：正式放行升正前不得增行"

    # 申报员无权补证
    trader_renew = client.post(
        "/api/certificates/renew", headers=trader,
        json={
            "participant_key": "GEN-EAST",
            "cert_no": "CERT-GE-2026-RENEW",
            "valid_from": (date.today() - timedelta(days=1)).isoformat(),
            "valid_to": (date.today() + timedelta(days=365)).isoformat(),
        },
    )
    assert trader_renew.status_code == 403, trader_renew.text

    # dispatcher 补证：服务端原子完成 证书更新 + 拒放审计 + 影子结案
    renew = client.post(
        "/api/certificates/renew", headers=disp,
        json={
            "participant_key": "GEN-EAST",
            "cert_no": "CERT-GE-2026-RENEW",
            "valid_from": (date.today() - timedelta(days=1)).isoformat(),
            "valid_to": (date.today() + timedelta(days=365)).isoformat(),
            "issuer": "电力交易中心",
        },
    )
    assert renew.status_code == 200, renew.text
    rbody = renew.json()
    assert rbody["audited_shadows"] >= 1

    with connect() as conn:
        shadow = conn.execute(
            "SELECT * FROM cert_reject_shadow WHERE id=?", (body["shadow_id"],)
        ).fetchone()
        assert shadow["shadow_status"] == "rejection_audited"
        assert shadow["resolved_at"]
        audits = conn.execute(
            "SELECT * FROM audit_logs WHERE action=? ORDER BY id", ("证书过期拒放",)
        ).fetchall()
    assert audits, "补证后必须原子写入拒放审计"
    assert any("GEN-EAST" in (a["target"] or "") or "GEN-EAST" in (a["detail_json"] or "") for a in audits)

    # 补证后联查翻正：闸页不再假通
    rows = _overview_rows(client, disp)
    east = _row(rows, pid, "GEN-EAST")
    assert east["cert_valid"] is True
    assert east["reportable"] is True


def test_shadow_list_endpoint_visible_to_viewer():
    client = TestClient(app)
    disp = _auth(client)
    viewer = _auth(client, "viewer", "view123")
    pid = _first_period_id(client, disp)
    client.post(
        "/api/gates/cert-intent", headers=_auth(client, "trader", "bid123"),
        json={"period_id": pid, "participant_key": "GEN-EAST"},
    )
    resp = client.get("/api/gates/shadow", headers=viewer)
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert any(s["participant_key"] == "GEN-EAST" and s["shadow_status"] == "pending" for s in items)


# ---------------------------------------------------------------------------
# 3. 前端五页之「申报闸页」「机组主体页」：必须有联查证书栏，禁止单点角标
# ---------------------------------------------------------------------------

def test_frontend_gate_view_has_joint_cert_columns_and_bindings():
    gate_view = FRONTEND / "js" / "views" / "gate_view.js"
    assert gate_view.exists(), "缺少独立的申报闸页视图 frontend/js/views/gate_view.js"
    src = gate_view.read_text(encoding="utf-8")
    for token in ("证书", "cert_valid", "reportable", "formal_release_count", "过期放行互斥"):
        assert token in src, f"申报闸页必须联查展示 {token}"
    # 假通防护：可报状态必须绑定联查字段，而不是写死
    assert "row.reportable" in src or "r.reportable" in src
    assert "row.cert_valid" in src or "r.cert_valid" in src

    app_js = (FRONTEND / "js" / "app.js").read_text(encoding="utf-8")
    assert "gate_view.js" in app_js and "gateOverview" in app_js, "app.js 必须挂载申报闸页并加载联查数据"

    participants_view = (FRONTEND / "js" / "views" / "participants_view.js").read_text(encoding="utf-8")
    assert "cert_valid_to" in participants_view and "证书" in participants_view, (
        "机组主体页必须新增证书有效期栏"
    )

    bid_view = (FRONTEND / "js" / "views" / "bid_curves.js").read_text(encoding="utf-8")
    assert "cert_valid" in bid_view or "cert_valid_to" in bid_view, "申报曲线页必须展示主体证书状态"

    audit_view = (FRONTEND / "js" / "views" / "audit_view.js").read_text(encoding="utf-8")
    assert "证书过期拒放" in audit_view or "cert" in audit_view.lower(), "操作审计页必须能看到证书拒放动作"

    board_view = (FRONTEND / "js" / "views" / "clearing_board.js").read_text(encoding="utf-8")
    assert "cert" in board_view.lower(), "出清看板页必须有证书闸联查指标"


def test_frontend_api_client_exposes_cert_gate_endpoints():
    api_js = (FRONTEND / "js" / "api.js").read_text(encoding="utf-8")
    for token in ("/api/gates/overview", "/api/gates/cert-release", "/api/gates/cert-intent",
                  "/api/gates/shadow", "/api/certificates/renew"):
        assert token in api_js, f"api.js 缺少 {token}"
