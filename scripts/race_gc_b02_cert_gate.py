#!/usr/bin/env python3
"""gridclear-bugfix-02 · 并发双请求抢闸口压迫脚本（race_gc_b02_cert_gate）。

场景：夹具「证书过期仍过申报闸」——GEN-EAST 证书已过期（fixtures/certificates.json）。
脚本以「每轮两个并发请求」的双请求模式冲击申报闸证书放行端点，压迫目标
PRESSURE_TARGET=120（任务硬指标：大于 110），分两段：

  Phase A（过期主体 GEN-EAST，同一「过期放行互斥」键）：
      120 次请求全部必须被甲写法事务硬拒（409 证书过期），
      gate_release_records 正式放行脏行 = 0，拒放逐笔记痕。
  Phase B（有效主体 GEN-WIND，同一互斥键）：
      120 次请求抢同一键，恰好 1 路胜出写一条 formal 放行行，
      其余 119 路为互斥败方并写「过期放行互斥败方」审计。

运行方式：
  python scripts/race_gc_b02_cert_gate.py                 # 进程内服务层并发（自带临时库）
  python scripts/race_gc_b02_cert_gate.py --pressure 120
  python scripts/race_gc_b02_cert_gate.py --base-url http://127.0.0.1:8000
      # 真实 HTTP 栈（需先启动 uvicorn，登录 dispatcher/grid123）

退出码 0 = 全部互斥/禁写不变量成立；非 0 = 裁决 FAIL（红灯复现）。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))

DEFAULT_PRESSURE = 120  # 压迫目标，硬要求 > 110
MIN_PRESSURE = 111


def resolve_pressure(raw: int | None) -> int:
    pressure = int(raw or DEFAULT_PRESSURE)
    if pressure <= 110:
        print(f"[race] 请求压力 {pressure} 未超过 110，按任务要求提升至 {DEFAULT_PRESSURE}")
        pressure = DEFAULT_PRESSURE
    return pressure


def paired_waves(pressure: int, worker, label: str) -> list[dict]:
    """把 pressure 个请求组织成 pressure/2 轮「双请求并发抢闸」。"""
    assert pressure % 2 == 0, "pressure 必须为偶数以组成双请求轮次"
    results: list[dict] = []
    rounds = pressure // 2
    for rnd in range(rounds):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(worker, rnd * 2 + i) for i in range(2)]
            results.extend(f.result() for f in futs)
        if (rnd + 1) % 20 == 0:
            print(f"[race:{label}] 已完成双请求轮次 {rnd + 1}/{rounds}")
    return results


# ---------------------------------------------------------------------------
# 进程内模式：直接调用闸口端点函数，每线程独立 sqlite 连接，临时库全种子
# ---------------------------------------------------------------------------

def run_inproc(pressure: int) -> tuple[bool, dict]:
    tmpdir = tempfile.mkdtemp(prefix="gc_b02_race_")
    db_path = Path(tmpdir) / "race_gc_b02.db"
    os.environ["GRIDCLEAR_DB_PATH"] = str(db_path)

    import db  # noqa: E402

    db.DB_PATH = db_path  # connect() 在 db 模块全局查找 DB_PATH
    db.init_db()

    from fastapi import HTTPException  # noqa: E402
    from fastapi.testclient import TestClient  # noqa: E402

    from app import app  # noqa: E402
    from gates_svc import CertReleaseIn, cert_release  # noqa: E402

    client = TestClient(app)
    login = client.post(
        "/api/login", json={"username": "dispatcher", "password": "grid123"}
    )
    login.raise_for_status()
    token = login.json()["token"]
    pid = client.get(
        "/api/market/periods", headers={"Authorization": f"Bearer {token}"}
    ).json()["items"][0]["id"]

    def worker(_idx: int, pkey: str = "", key_holder: dict | None = None) -> dict:
        try:
            resp = cert_release(
                CertReleaseIn(period_id=pid, participant_key=pkey),
                authorization="Bearer " + token,
            )
            return {"ok": True, "status": 200, "release_id": resp.get("release_id"),
                    "mutex_key": resp.get("mutex_key")}
        except HTTPException as exc:
            return {"ok": False, "status": exc.status_code, "detail": str(exc.detail)}

    print(f"[race] mode=inproc db={db_path} period_id={pid} pressure={pressure}")
    print(f"PRESSURE_TARGET={pressure}")

    # Phase A：过期主体双抢
    phase_a = paired_waves(
        pressure, lambda i: worker(i, "GEN-EAST"), "expired-GEN-EAST"
    )
    a_rejected = [r for r in phase_a if not r["ok"] and r["status"] == 409]
    a_5xx = [r for r in phase_a if r["status"] >= 500]

    # Phase B：有效主体同键争用
    phase_b = paired_waves(
        pressure, lambda i: worker(i, "GEN-WIND"), "valid-GEN-WIND"
    )
    b_wins = [r for r in phase_b if r["ok"]]
    b_losers = [r for r in phase_b if not r["ok"] and r["status"] == 409]
    b_5xx = [r for r in phase_b if r["status"] >= 500]

    with db.connect() as conn:
        a_formal = conn.execute(
            "SELECT COUNT(*) c FROM gate_release_records WHERE period_id=? AND participant_key='GEN-EAST'",
            (pid,),
        ).fetchone()["c"]
        a_reject_traces = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='证书过期拒放'"
        ).fetchone()["c"]
        b_formal = conn.execute(
            "SELECT COUNT(*) c FROM gate_release_records WHERE period_id=? AND participant_key='GEN-WIND'",
            (pid,),
        ).fetchone()["c"]
        b_mutex = conn.execute(
            "SELECT COUNT(*) c FROM cert_gate_mutex WHERE participant_key='GEN-WIND' AND period_id=?",
            (pid,),
        ).fetchone()["c"]
        b_loser_traces = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='过期放行互斥败方'"
        ).fetchone()["c"]

    stats = {
        "mode": "inproc",
        "pressure": pressure,
        "phase_a_requests": len(phase_a),
        "phase_a_rejected_409": len(a_rejected),
        "phase_a_5xx": len(a_5xx),
        "phase_a_formal_dirty_rows": a_formal,
        "phase_a_reject_traces": a_reject_traces,
        "phase_b_requests": len(phase_b),
        "phase_b_winners": len(b_wins),
        "phase_b_losers_409": len(b_losers),
        "phase_b_5xx": len(b_5xx),
        "phase_b_formal_rows": b_formal,
        "phase_b_mutex_rows": b_mutex,
        "phase_b_loser_traces": b_loser_traces,
    }
    for k, v in stats.items():
        print(f"[race-stat] {k}={v}")

    ok = (
        len(a_rejected) == pressure
        and not a_5xx
        and a_formal == 0
        and a_reject_traces >= pressure
        and len(b_wins) == 1
        and len(b_losers) == pressure - 1
        and not b_5xx
        and b_formal == 1
        and b_mutex == 1
        and b_loser_traces == pressure - 1
    )
    return ok, stats


# ---------------------------------------------------------------------------
# 真实 HTTP 模式：stdlib urllib + 线程池，打已运行的 uvicorn
# ---------------------------------------------------------------------------

def _http_request(base: str, method: str, path: str, token: str | None = None,
                  body: dict | None = None, timeout: float = 30.0) -> tuple[int, dict]:
    data = json.dumps(body or {}, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base.rstrip("/") + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            return exc.code, {"raw": raw}


def run_http(base_url: str, pressure: int) -> tuple[bool, dict]:
    status, login = _http_request(base_url, "POST", "/api/login",
                                  body={"username": "dispatcher", "password": "grid123"})
    if status != 200:
        print(f"[race] HTTP 登录失败 {status}: {login}")
        return False, {"mode": "http", "login_status": status}
    token = login["token"]
    periods = _http_request(base_url, "GET", "/api/market/periods", token)[1]["items"]
    pid = periods[0]["id"]

    def snapshot() -> dict:
        _, ov = _http_request(base_url, "GET", "/api/gates/overview", token)
        rows = [r for r in ov["items"] if r["period_id"] == pid]
        ea = next(r for r in rows if r["participant_key"] == "GEN-EAST")
        gw = next(r for r in rows if r["participant_key"] == "GEN-WIND")
        _, logs_r = _http_request(
            base_url, "GET", "/api/audit/logs?action=" + urllib.parse.quote("证书过期拒放") + "&limit=300", token
        )
        _, logs_l = _http_request(
            base_url, "GET", "/api/audit/logs?action=" + urllib.parse.quote("过期放行互斥败方") + "&limit=300", token
        )
        return {
            "ea_formal": ea["formal_release_count"],
            "gw_formal": gw["formal_release_count"],
            "ea_reportable": ea["reportable"],
            "reject_audits": len(logs_r.get("items", [])),
            "loser_audits": len(logs_l.get("items", [])),
        }

    import urllib.parse  # noqa: E402

    before = snapshot()
    print(f"[race] mode=http base={base_url} period_id={pid} pressure={pressure}")
    print(f"PRESSURE_TARGET={pressure}")
    print(f"[race] before={before}")

    def worker(_idx: int, pkey: str = "") -> dict:
        code, data = _http_request(
            base_url, "POST", "/api/gates/cert-release", token,
            body={"period_id": pid, "participant_key": pkey},
        )
        return {"ok": code == 200, "status": code, "detail": data.get("detail")}

    phase_a = paired_waves(pressure, lambda i: worker(i, "GEN-EAST"), "http-expired")
    phase_b = paired_waves(pressure, lambda i: worker(i, "GEN-WIND"), "http-valid")
    after = snapshot()

    a_rejected = [r for r in phase_a if r["status"] == 409]
    a_5xx = [r for r in phase_a if r["status"] >= 500]
    b_wins = [r for r in phase_b if r["ok"]]
    b_409 = [r for r in phase_b if r["status"] == 409]
    b_5xx = [r for r in phase_b if r["status"] >= 500]

    stats = {
        "mode": "http", "base_url": base_url, "pressure": pressure,
        "before": before, "after": after,
        "phase_a_rejected_409": len(a_rejected), "phase_a_5xx": len(a_5xx),
        "phase_a_formal_delta": after["ea_formal"] - before["ea_formal"],
        "phase_a_reportable_after": after["ea_reportable"],
        "phase_b_winners": len(b_wins), "phase_b_409": len(b_409), "phase_b_5xx": len(b_5xx),
        "phase_b_formal_delta": after["gw_formal"] - before["gw_formal"],
    }
    for k, v in stats.items():
        print(f"[race-stat] {k}={v}")

    ok = (
        len(a_rejected) == pressure
        and not a_5xx
        and stats["phase_a_formal_delta"] == 0
        and after["ea_reportable"] is False
        and not b_5xx
        and len(b_wins) <= 1  # 同键至多一路胜出（库内已有键时为 0）
        and len(b_wins) + len(b_409) == pressure
        and stats["phase_b_formal_delta"] <= 1
    )
    return ok, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="gridclear-bugfix-02 证书闸并发抢键压迫脚本")
    parser.add_argument("--pressure", type=int, default=DEFAULT_PRESSURE,
                        help="每段并发请求数（压迫目标，须 > 110，默认 120）")
    parser.add_argument("--base-url", default="",
                        help="已运行服务地址（如 http://127.0.0.1:8000）；缺省走进程内模式")
    args = parser.parse_args()

    pressure = resolve_pressure(args.pressure)
    print("=" * 72)
    print(f"RACE gc_b02_cert_gate · 过期放行互斥 · PRESSURE_TARGET={pressure} (>110)")
    print("=" * 72)

    if args.base_url:
        ok, _stats = run_http(args.base_url, pressure)
        mode = "http"
    else:
        ok, _stats = run_inproc(pressure)
        mode = "inproc"

    verdict = "OK" if ok else "FAIL"
    print("-" * 72)
    print(f"PRESSURE_TARGET={pressure}")
    print(f"RACE_GC_B02 verdict={verdict} pressure_target={pressure} mode={mode}")
    print("=" * 72)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
