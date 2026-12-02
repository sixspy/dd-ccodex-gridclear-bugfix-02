"""申报闸服务（gridclear-bugfix-02）：关闸、证书联查、甲/乙两条放行落库路径。

- ``GET /api/gates``：时段闸状态（原有）。
- ``GET /api/gates/overview``：申报闸页数据源——证书有效期栏与放行记录联查，
  逐「时段 × 主体」给出 cert_valid / reportable / 正式放行计数。
- ``POST /api/gates/cert-release``：**写法甲**。证书有效核验与正式放行行
  捆同一事务，并抢「过期放行互斥」键；过期则事务回滚、正式放行无新行，
  拒放/败方另开独立事务记审计痕。
- ``POST /api/gates/cert-intent`` + ``GET /api/gates/shadow``：**写法乙**。
  过期放行意图进影子拒放表，正式放行升正前不增；补证原子结案见 cert_svc。

甲、乙为两条独立落库路径（不同表、不同端点、不同事务语义），禁混修。
"""
from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher, require_trader_or_dispatcher
from cert_svc import (
    ACTION_CERT_REJECT,
    ACTION_CERT_RELEASE,
    ACTION_MUTEX_LOSER,
    MUTEX_KIND,
    cert_state,
    get_cert,
    mutex_key_for,
    reject_detail,
)
from db import (
    append_audit_trace,
    connect,
    gate_is_closed,
    now_iso,
    write_audit,
    write_history,
)

router = APIRouter(tags=["gates"])


@router.get("/api/gates")
def list_gates(authorization: AuthHeader):
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT gs.period_id, dp.period_code, md.trade_date, gs.state, gs.closed_by, gs.closed_at,
                      dp.demand_mwh, dp.hour_start, dp.hour_end
               FROM gate_states gs
               JOIN delivery_periods dp ON dp.id=gs.period_id
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY md.trade_date, dp.hour_start"""
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.post("/api/gates/{period_id}/close")
def close_gate(period_id: int, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        per = conn.execute(
            "SELECT id, gate_state FROM delivery_periods WHERE id=?", (period_id,)
        ).fetchone()
        if not per:
            raise HTTPException(404, "交割时段不存在")
        if gate_is_closed(conn, period_id):
            raise HTTPException(409, "申报闸已关闭")
        conn.execute(
            "UPDATE delivery_periods SET gate_state='closed' WHERE id=?",
            (period_id,),
        )
        conn.execute(
            """INSERT INTO gate_states(period_id,state,closed_by,closed_at)
               VALUES (?,?,?,?)
               ON CONFLICT(period_id) DO UPDATE SET state='closed', closed_by=excluded.closed_by,
                 closed_at=excluded.closed_at""",
            (period_id, "closed", user, now_iso()),
        )
        write_history(conn, "gate_states", period_id, "state", "open", "closed", user)
        write_audit(conn, user, "关申报闸", f"period:{period_id}", {})
        conn.commit()
    return {"period_id": period_id, "state": "closed"}


# ---------------------------------------------------------------------------
# 申报闸页：证书有效期栏 × 放行记录 联查
# ---------------------------------------------------------------------------

def _cert_row_fields(state: dict) -> dict:
    """把 cert_state 的内部键映射成闸页联查的 cert_* 列名。"""
    return {
        "cert_no": state["cert_no"],
        "cert_valid_from": state["valid_from"],
        "cert_valid_to": state["valid_to"],
        "cert_valid": state["cert_valid"],
        "cert_expired": state["cert_expired"],
        "cert_not_yet_valid": state["cert_not_yet_valid"],
        "cert_reason": state["reason"],
        "cert_reason_text": state["reason_text"],
        "cert_days_left": state["days_left"],
    }


@router.get("/api/gates/overview")
def gate_overview(authorization: AuthHeader):
    """逐时段 × 逐主体联查闸状态、证书有效期、正式放行记录与影子待结。"""
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        periods = conn.execute(
            """SELECT dp.id AS period_id, dp.period_code, dp.hour_start, dp.hour_end,
                      dp.demand_mwh, dp.gate_state AS period_gate_state, md.trade_date,
                      COALESCE(gs.state, dp.gate_state) AS gate_state
               FROM delivery_periods dp
               JOIN market_days md ON md.id=dp.market_day_id
               LEFT JOIN gate_states gs ON gs.period_id=dp.id
               ORDER BY md.trade_date, dp.hour_start"""
        ).fetchall()
        participants = conn.execute(
            """SELECT participant_key, participant_name, category, status AS participant_status
               FROM participants ORDER BY participant_key"""
        ).fetchall()
        certs = {
            r["participant_key"]: r
            for r in conn.execute("SELECT * FROM participant_certs")
        }
        release_stats = {
            (r["period_id"], r["participant_key"]): r
            for r in conn.execute(
                """SELECT period_id, participant_key,
                          COUNT(*) AS formal_release_count,
                          MAX(created_at) AS latest_release_at
                   FROM gate_release_records
                   GROUP BY period_id, participant_key"""
            )
        }
        shadow_stats = {
            (r["period_id"], r["participant_key"]): r["c"]
            for r in conn.execute(
                """SELECT period_id, participant_key, COUNT(*) AS c
                   FROM cert_reject_shadow
                   WHERE shadow_status='pending'
                   GROUP BY period_id, participant_key"""
            )
        }

        items: list[dict] = []
        for per in periods:
            gate_open = per["gate_state"] != "closed"
            for pt in participants:
                pkey = pt["participant_key"]
                state = cert_state(certs.get(pkey))
                rel = release_stats.get((per["period_id"], pkey))
                items.append(
                    {
                        "period_id": per["period_id"],
                        "period_code": per["period_code"],
                        "trade_date": per["trade_date"],
                        "hour_start": per["hour_start"],
                        "hour_end": per["hour_end"],
                        "gate_state": per["gate_state"],
                        "period_gate_open": gate_open,
                        "participant_key": pkey,
                        "participant_name": pt["participant_name"],
                        "category": pt["category"],
                        "participant_status": pt["participant_status"],
                        **_cert_row_fields(state),
                        # 证书闸硬条件：过期/无证书一律不可报（戳破「可报」假通）
                        "reportable": bool(state["cert_valid"]),
                        "can_report": bool(state["cert_valid"] and gate_open),
                        "report_block_reason": None if state["cert_valid"] else state["reason_text"],
                        "formal_release_count": rel["formal_release_count"] if rel else 0,
                        "latest_release_at": rel["latest_release_at"] if rel else None,
                        "pending_shadow_count": shadow_stats.get((per["period_id"], pkey), 0),
                    }
                )
    return {"items": items}


@router.get("/api/gates/shadow")
def list_cert_shadow(authorization: AuthHeader):
    """乙写法影子拒放表检索（操作审计/申报闸页共用）。"""
    from auth import require_user

    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT s.*, p.participant_name, dp.period_code, md.trade_date
               FROM cert_reject_shadow s
               LEFT JOIN participants p ON p.participant_key=s.participant_key
               LEFT JOIN delivery_periods dp ON dp.id=s.period_id
               LEFT JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY s.id DESC LIMIT 200"""
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# 写法乙：过期放行意图 → 影子拒放表（正式放行不增）
# ---------------------------------------------------------------------------

class CertIntentIn(BaseModel):
    period_id: int
    participant_key: str
    unit_code: str | None = None
    intent_action: str = "curve_release"


@router.post("/api/gates/cert-intent")
def cert_intent(body: CertIntentIn, authorization: AuthHeader):
    """申报员/调度把过期主体的放行意图登记进影子拒放表。"""
    user = require_trader_or_dispatcher(authorization)
    with connect() as conn:
        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (body.period_id,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        if not conn.execute(
            "SELECT participant_key FROM participants WHERE participant_key=?",
            (body.participant_key,),
        ).fetchone():
            raise HTTPException(404, f"市场主体不存在: {body.participant_key}")
        if body.unit_code and not conn.execute(
            "SELECT unit_code FROM generating_units WHERE unit_code=? AND owner_key=?",
            (body.unit_code, body.participant_key),
        ).fetchone():
            raise HTTPException(400, "机组与申报主体归属不一致")

        state = cert_state(get_cert(conn, body.participant_key))
        if state["cert_valid"]:
            raise HTTPException(
                409,
                "主体证书有效，不走影子拒放；请调用 /api/gates/cert-release 正式放行",
            )

        cur = conn.execute(
            """INSERT INTO cert_reject_shadow(period_id,participant_key,unit_code,intent_action,
                   cert_no,cert_valid_to,reason,shadow_status,actor,detail_json,created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                body.period_id,
                body.participant_key,
                body.unit_code,
                body.intent_action,
                state["cert_no"],
                state["valid_to"],
                state["reason"],
                "pending",
                user,
                json.dumps({"reason_text": state["reason_text"]}, ensure_ascii=False),
                now_iso(),
            ),
        )
        shadow_id = cur.lastrowid
        conn.commit()

    return {
        "ok": True,
        "shadow_id": shadow_id,
        "routed": "shadow_reject",
        "shadow_status": "pending",
        "formal_release_id": None,
        "cert_valid": False,
        "reason": state["reason"],
        "reason_text": state["reason_text"],
    }


# ---------------------------------------------------------------------------
# 写法甲：证书核验 + 正式放行记录 同一事务 + 「过期放行互斥」键
# ---------------------------------------------------------------------------

class CertReleaseIn(BaseModel):
    period_id: int
    participant_key: str
    unit_code: str | None = None


@router.post("/api/gates/cert-release")
def cert_release(body: CertReleaseIn, authorization: AuthHeader):
    """甲写法正式放行：同事务核验证书、抢互斥键、写 formal 放行行。

    过期/无证书 → 事务回滚，``gate_release_records`` 无新行；
    互斥键冲突 → 败方记 ``过期放行互斥败方`` 审计，正式放行禁写。
    """
    user = require_dispatcher(authorization)

    # 引用完整性预检
    with connect() as conn:
        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (body.period_id,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        if not conn.execute(
            "SELECT participant_key FROM participants WHERE participant_key=?",
            (body.participant_key,),
        ).fetchone():
            raise HTTPException(404, f"市场主体不存在: {body.participant_key}")
        if body.unit_code and not conn.execute(
            "SELECT unit_code FROM generating_units WHERE unit_code=? AND owner_key=?",
            (body.unit_code, body.participant_key),
        ).fetchone():
            raise HTTPException(400, "机组与申报主体归属不一致")

    key = mutex_key_for(body.period_id, body.participant_key)
    conn = connect()
    release_id: int | None = None
    state: dict = {}
    try:
        # 显式立即拿写锁，保证并发双请求在 SQLite 层串行化
        conn.execute("BEGIN IMMEDIATE")

        # 1) 抢「过期放行互斥」键段（独立表，主键即互斥键）
        try:
            conn.execute(
                """INSERT INTO cert_gate_mutex(lock_key,kind,participant_key,period_id,holder,acquired_at)
                   VALUES (?,?,?,?,?,?)""",
                (key, MUTEX_KIND, body.participant_key, body.period_id, user, now_iso()),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            append_audit_trace(
                user,
                ACTION_MUTEX_LOSER,
                f"mutex:{key}",
                {
                    "period_id": body.period_id,
                    "participant_key": body.participant_key,
                    "mutex_key": key,
                    "outcome": "loser",
                    "formal_release_written": False,
                },
            )
            raise HTTPException(
                409,
                f"「{MUTEX_KIND}」键已被占用：本请求为败方并已记痕，正式放行禁写（key={key}）",
            ) from None

        # 2) 证书有效核验与放行记录捆同一事务
        state = cert_state(get_cert(conn, body.participant_key))
        if not state["cert_valid"]:
            # 甲写法：事务失败 → 互斥占用与正式放行一并回滚，正式放行无新行
            conn.rollback()
            append_audit_trace(
                user,
                ACTION_CERT_REJECT,
                f"participant:{body.participant_key}",
                {
                    "period_id": body.period_id,
                    "unit_code": body.unit_code,
                    "mutex_key": key,
                    "reason": state["reason"],
                    "reason_text": state["reason_text"],
                    "cert_valid_to": state["valid_to"],
                    "outcome": "jia_transaction_rolled_back",
                },
            )
            raise HTTPException(
                409,
                reject_detail(body.participant_key, state, "证书核验放行"),
            )

        # 3) 有效：写正式放行行（mutex_key UNIQUE 再兜底）+ 成功审计，同事务提交
        cur = conn.execute(
            """INSERT INTO gate_release_records(period_id,participant_key,unit_code,
                   cert_no,cert_valid_to,mutex_key,release_kind,actor,created_at)
               VALUES (?,?,?,?,?,?, 'formal', ?,?)""",
            (
                body.period_id,
                body.participant_key,
                body.unit_code,
                state["cert_no"],
                state["valid_to"],
                key,
                user,
                now_iso(),
            ),
        )
        release_id = int(cur.lastrowid)
        write_audit(
            conn,
            user,
            ACTION_CERT_RELEASE,
            f"period:{body.period_id}",
            {
                "participant_key": body.participant_key,
                "unit_code": body.unit_code,
                "release_id": release_id,
                "mutex_key": key,
                "cert_no": state["cert_no"],
                "cert_valid_to": state["valid_to"],
            },
        )
        conn.commit()
    except HTTPException:
        raise
    except sqlite3.IntegrityError as exc:
        conn.rollback()
        append_audit_trace(
            user,
            ACTION_MUTEX_LOSER,
            f"mutex:{key}",
            {"mutex_key": key, "outcome": "loser", "integrity": str(exc)},
        )
        raise HTTPException(409, "放行互斥键冲突，正式放行未写入") from exc
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    with connect() as conn:
        formal_count = conn.execute(
            "SELECT COUNT(*) AS c FROM gate_release_records WHERE mutex_key=?", (key,)
        ).fetchone()["c"]

    return {
        "ok": True,
        "release_id": release_id,
        "mutex_key": key,
        "release_kind": "formal",
        "cert_no": state.get("cert_no"),
        "cert_valid_to": state.get("valid_to"),
        "formal_release_count": formal_count,
    }
