"""gridclear-bugfix-02 · 测丙（「过期放行互斥」键争用）。

红灯症状（任务卡原话）：「断言丙：两路抢互斥键双成」
「争用失败测断言过期放行双成」「并发双请求脚本抢闸口」。

钉死互斥契约：
- 互斥键段：``gc_b02:过期放行互斥:period:<pid>:subject:<pkey>``，
  落在独立的 ``cert_gate_mutex`` 键表与 ``gate_release_records.mutex_key``
  唯一约束上（「键『过期放行互斥』另段」）。
- 过期主体并发双抢：所有请求一律拒放，正式放行脏行 = 0，拒放逐笔记痕。
- 有效主体并发抢同一键：恰好一路胜出写一条 formal 行，其余为败方，
  败方写 ``过期放行互斥败方`` 审计，正式放行禁写。
- 压迫脚本 ``scripts/race_gc_b02_cert_gate.py`` 必须存在且
  ``PRESSURE_TARGET > 110``（默认 120），以子进程实跑并断言 verdict=OK。
"""
from __future__ import annotations

import sys
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import db  # noqa: E402
from app import app  # noqa: E402
from db import connect, init_db  # noqa: E402

PRESSURE = 120  # 压迫目标，必须 > 110


@pytest.fixture(autouse=True)
def _tmp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "gc_b02_race.db")
    init_db()
    yield


def _token(client: TestClient, user: str = "dispatcher", password: str = "grid123") -> str:
    resp = client.post("/api/login", json={"username": user, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


def _first_period_id(client: TestClient, token: str) -> int:
    headers = {"Authorization": "Bearer " + token}
    return client.get("/api/market/periods", headers=headers).json()["items"][0]["id"]


def _call_release_direct(token: str, pid: int, pkey: str):
    """在当前工作线程内直接调用闸口端点（每线程各自开 sqlite 连接）。"""
    from gates_svc import CertReleaseIn, cert_release

    try:
        result = cert_release(
            CertReleaseIn(period_id=pid, participant_key=pkey),
            authorization="Bearer " + token,
        )
        return ("win", result)
    except HTTPException as exc:
        return ("reject", exc.status_code, str(exc.detail))


def _table_count(table: str, where: str = "", args: tuple = ()) -> int:
    with connect() as conn:
        return conn.execute(
            f"SELECT COUNT(*) AS c FROM {table} {where}", args
        ).fetchone()["c"]


# ---------------------------------------------------------------------------
# 0. 压迫脚本：存在、可跑、压力 > 110、裁决 OK
# ---------------------------------------------------------------------------

def test_race_script_exists_and_pressure_above_110():
    script = ROOT / "scripts" / "race_gc_b02_cert_gate.py"
    assert script.exists(), "缺少并发压迫脚本 scripts/race_gc_b02_cert_gate.py（禁止跳过）"
    proc = subprocess.run(
        [sys.executable, str(script), "--pressure", str(PRESSURE)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=240,
    )
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, f"压迫脚本必须裁决 OK:\n{out[-3000:]}"
    assert "PRESSURE_TARGET=120" in out, out[-2000:]
    assert "RACE_GC_B02 verdict=OK" in out, out[-2000:]
    # 任务卡硬指标：压迫目标大于 110
    import re

    m = re.search(r"PRESSURE_TARGET=(\d+)", out)
    assert m and int(m.group(1)) > 110


# ---------------------------------------------------------------------------
# 1. 过期主体并发双抢：双成（红灯症状）必须消失 → 零脏行、逐笔记痕
# ---------------------------------------------------------------------------

def test_concurrent_expired_release_never_double_formal():
    client = TestClient(app)
    token = _token(client)
    pid = _first_period_id(client, token)
    key_like = f"gc_b02:过期放行互斥:period:{pid}:subject:GEN-EAST"

    n = 16
    barrier = threading.Barrier(n)

    def worker(_i: int):
        barrier.wait()
        return _call_release_direct(token, pid, "GEN-EAST")

    with ThreadPoolExecutor(max_workers=n) as pool:
        outcomes = list(pool.map(worker, range(n)))

    wins = [o for o in outcomes if o[0] == "win"]
    rejects = [o for o in outcomes if o[0] == "reject"]
    assert wins == [], f"过期主体并发请求不得有任何放行成功: {wins}"
    assert len(rejects) == n
    assert all(code == 409 for _, code, _msg in rejects), outcomes

    formal = _table_count(
        "gate_release_records",
        "WHERE period_id=? AND participant_key='GEN-EAST'",
        (pid,),
    )
    assert formal == 0, "过期放行并发抢闸后正式放行脏行必须为 0（红灯：过期放行双成）"

    traces = _table_count("audit_logs", "WHERE action=?", ("证书过期拒放",))
    assert traces >= n, f"每一笔过期拒放都应记痕，期望 >= {n}，实际 {traces}"

    # 互斥键段不得残留过期主体的占用键（失败事务回滚）
    mutex_rows = _table_count("cert_gate_mutex", "WHERE lock_key=?", (key_like,))
    assert mutex_rows == 0


# ---------------------------------------------------------------------------
# 2. 有效主体两路/多路抢互斥键：单胜 + 败方记痕 + 正式行唯一
# ---------------------------------------------------------------------------

def test_concurrent_valid_release_mutex_single_winner_loser_traced():
    client = TestClient(app)
    token = _token(client)
    pid = _first_period_id(client, token)

    n = 24
    barrier = threading.Barrier(n)

    def worker(_i: int):
        barrier.wait()
        return _call_release_direct(token, pid, "GEN-WIND")

    with ThreadPoolExecutor(max_workers=n) as pool:
        outcomes = list(pool.map(worker, range(n)))

    wins = [o for o in outcomes if o[0] == "win"]
    losers = [o for o in outcomes if o[0] == "reject" and o[1] == 409]
    assert len(wins) == 1, f"互斥键必须只有一路胜出，实际胜 {len(wins)}: {outcomes}"
    assert len(losers) == n - 1, f"其余 {n - 1} 路必须为互斥败方 409"

    with connect() as conn:
        rec = conn.execute(
            "SELECT mutex_key FROM gate_release_records WHERE participant_key='GEN-WIND' AND period_id=?",
            (pid,),
        ).fetchall()
        assert len(rec) == 1, "正式放行行必须唯一"
        key = rec[0]["mutex_key"]
        assert "过期放行互斥" in key
        formal_by_key = conn.execute(
            "SELECT COUNT(*) c FROM gate_release_records WHERE mutex_key=?", (key,)
        ).fetchone()["c"]
        mutex_by_key = conn.execute(
            "SELECT COUNT(*) c FROM cert_gate_mutex WHERE lock_key=?", (key,)
        ).fetchone()["c"]
        loser_traces = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action=?", ("过期放行互斥败方",)
        ).fetchone()["c"]
    assert formal_by_key == 1
    assert mutex_by_key == 1, "互斥键表中该键只允许一行"
    assert loser_traces == n - 1, f"败方必须逐笔记痕，期望 {n - 1}，实际 {loser_traces}"


# ---------------------------------------------------------------------------
# 3. 真实 HTTP 栈并发（TestClient 线程 + 脚本同源契约）冒烟
# ---------------------------------------------------------------------------

def test_http_concurrent_pair_race_via_testclient():
    client = TestClient(app)
    token = _token(client)
    headers = {"Authorization": "Bearer " + token}
    pid = _first_period_id(client, token)

    def post_once(_i: int):
        r = client.post(
            "/api/gates/cert-release",
            headers=headers,
            json={"period_id": pid, "participant_key": "GEN-WIND"},
        )
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = list(pool.map(post_once, range(2)))
    # 第一次（本测试库内）必为 200 与 409 的组合；顺序不定
    assert sorted(codes) == [200, 409], codes
    assert _table_count(
        "gate_release_records",
        "WHERE period_id=? AND participant_key='GEN-WIND'",
        (pid,),
    ) == 1
