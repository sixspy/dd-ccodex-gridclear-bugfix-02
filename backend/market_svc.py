"""交易日历、主体、机组与申报曲线查询。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_trader_or_dispatcher, require_user
from cert_svc import ACTION_CERT_REJECT, cert_state, get_cert, reject_detail
from db import append_audit_trace, connect, now_iso, write_audit

router = APIRouter(tags=["market"])


class BidSegmentIn(BaseModel):
    period_id: int
    unit_code: str
    segment_no: int
    price_yuan_mwh: float
    quantity_mwh: float


@router.get("/api/market/days")
def market_days(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM market_days ORDER BY trade_date DESC"
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/market/periods")
def delivery_periods(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT dp.*, md.trade_date
               FROM delivery_periods dp
               JOIN market_days md ON md.id=dp.market_day_id
               ORDER BY md.trade_date, dp.hour_start"""
        ).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/api/market/participants")
def participants(authorization: AuthHeader):
    """机组主体页数据源：主体 + 证书有效期栏联查（gridclear-bugfix-02）。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT p.*, c.cert_no AS cert_no,
                      c.valid_from AS cert_valid_from,
                      c.valid_to AS cert_valid_to,
                      c.issuer AS cert_issuer,
                      c.updated_at AS cert_updated_at
               FROM participants p
               LEFT JOIN participant_certs c ON c.participant_key=p.participant_key
               ORDER BY p.participant_key"""
        ).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            state = cert_state(
                {
                    "cert_no": item.get("cert_no"),
                    "valid_from": item.get("cert_valid_from"),
                    "valid_to": item.get("cert_valid_to"),
                }
                if item.get("cert_valid_to")
                else None
            )
            item["cert_valid"] = state["cert_valid"]
            item["cert_expired"] = state["cert_expired"]
            item["cert_reason"] = state["reason"]
            item["cert_reason_text"] = state["reason_text"]
            item["cert_days_left"] = state["days_left"]
            items.append(item)
    return {"items": items}


@router.get("/api/market/units")
def generating_units(authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT gu.*, p.participant_name AS owner_name,
                      c.cert_no AS owner_cert_no,
                      c.valid_from AS owner_cert_valid_from,
                      c.valid_to AS owner_cert_valid_to
               FROM generating_units gu
               LEFT JOIN participants p ON p.participant_key=gu.owner_key
               LEFT JOIN participant_certs c ON c.participant_key=gu.owner_key
               ORDER BY gu.unit_code"""
        ).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            state = cert_state(
                {
                    "cert_no": item.get("owner_cert_no"),
                    "valid_from": item.get("owner_cert_valid_from"),
                    "valid_to": item.get("owner_cert_valid_to"),
                }
                if item.get("owner_cert_valid_to")
                else None
            )
            item["owner_cert_valid"] = state["cert_valid"]
            item["owner_cert_expired"] = state["cert_expired"]
            items.append(item)
    return {"items": items}


@router.get("/api/market/bids/{period_id}")
def bids_for_period(period_id: int, authorization: AuthHeader):
    """申报曲线页数据：报价段联查机组归属主体与证书有效期。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT bs.*, gu.unit_name, gu.fuel_type, gu.owner_key,
                      p.participant_name AS owner_name,
                      c.cert_no AS owner_cert_no,
                      c.valid_from AS cert_valid_from,
                      c.valid_to AS cert_valid_to
               FROM bid_segments bs
               JOIN generating_units gu ON gu.unit_code=bs.unit_code
               LEFT JOIN participants p ON p.participant_key=gu.owner_key
               LEFT JOIN participant_certs c ON c.participant_key=gu.owner_key
               WHERE bs.period_id=?
               ORDER BY bs.unit_code, bs.segment_no""",
            (period_id,),
        ).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            state = cert_state(
                {
                    "cert_no": item.get("owner_cert_no"),
                    "valid_from": item.get("cert_valid_from"),
                    "valid_to": item.get("cert_valid_to"),
                }
                if item.get("cert_valid_to")
                else None
            )
            item["cert_valid"] = state["cert_valid"]
            item["cert_expired"] = state["cert_expired"]
            item["cert_reason_text"] = state["reason_text"]
            items.append(item)
    return {"period_id": period_id, "items": items}


@router.post("/api/market/bids")
def submit_bid(body: BidSegmentIn, authorization: AuthHeader):
    user = require_trader_or_dispatcher(authorization)
    with connect() as conn:
        if not conn.execute(
            "SELECT id FROM delivery_periods WHERE id=?", (body.period_id,)
        ).fetchone():
            raise HTTPException(404, "交割时段不存在")
        gate = conn.execute(
            "SELECT state FROM gate_states WHERE period_id=?", (body.period_id,)
        ).fetchone()
        if gate and gate["state"] == "closed":
            raise HTTPException(409, "申报闸已关，不可再报")
        # gridclear-bugfix-02：证书闸——机组归属主体证书过期则曲线不得过申报闸
        unit = conn.execute(
            "SELECT owner_key FROM generating_units WHERE unit_code=?",
            (body.unit_code,),
        ).fetchone()
        if not unit:
            raise HTTPException(404, f"机组不存在: {body.unit_code}")
        owner_key = unit["owner_key"]
        cert = get_cert(conn, owner_key)
        cert_state_row = cert_state(cert)
        if not cert_state_row["cert_valid"]:
            append_audit_trace(
                user,
                ACTION_CERT_REJECT,
                f"participant:{owner_key}",
                {
                    "period_id": body.period_id,
                    "unit_code": body.unit_code,
                    "segment_no": body.segment_no,
                    "reason": cert_state_row["reason"],
                    "reason_text": cert_state_row["reason_text"],
                    "cert_valid_to": cert_state_row["valid_to"],
                    "outcome": "curve_bid_blocked",
                },
            )
            raise HTTPException(
                409,
                reject_detail(owner_key, cert_state_row, "申报曲线提交"),
            )
        conn.execute(
            """INSERT INTO bid_segments(period_id,unit_code,segment_no,price_yuan_mwh,
               quantity_mwh,bid_status,submitted_by,submitted_at)
               VALUES (?,?,?,?,?,?,?,?)
               ON CONFLICT(period_id,unit_code,segment_no) DO UPDATE SET
                 price_yuan_mwh=excluded.price_yuan_mwh,
                 quantity_mwh=excluded.quantity_mwh,
                 submitted_by=excluded.submitted_by,
                 submitted_at=excluded.submitted_at""",
            (
                body.period_id,
                body.unit_code,
                body.segment_no,
                body.price_yuan_mwh,
                body.quantity_mwh,
                "submitted",
                user,
                now_iso(),
            ),
        )
        write_audit(conn, user, "提交报价段", body.unit_code, body.model_dump())
        conn.commit()
    return {"saved": True}


@router.get("/api/market/dashboard/{period_id}")
def period_dashboard(period_id: int, authorization: AuthHeader):
    require_user(authorization)
    with connect() as conn:
        per = conn.execute(
            """SELECT dp.*, md.trade_date
               FROM delivery_periods dp
               JOIN market_days md ON md.id=dp.market_day_id
               WHERE dp.id=?""",
            (period_id,),
        ).fetchone()
        if not per:
            raise HTTPException(404, "交割时段不存在")
        snap = conn.execute(
            """SELECT * FROM clearing_snapshots WHERE period_id=?
               ORDER BY id DESC LIMIT 1""",
            (period_id,),
        ).fetchone()
        gate = conn.execute(
            "SELECT state FROM gate_states WHERE period_id=?", (period_id,)
        ).fetchone()
        lock = conn.execute(
            "SELECT locked FROM congestion_locks WHERE period_id=?", (period_id,)
        ).fetchone()
        formal_sum = conn.execute(
            """SELECT COALESCE(SUM(energy_mwh),0) s FROM settlement_entries
               WHERE period_id=? AND entry_kind='formal'""",
            (period_id,),
        ).fetchone()["s"]

        # gridclear-bugfix-02：出清看板联查证书闸与本时段放行记录
        cert_rows = conn.execute(
            """SELECT p.participant_key, p.participant_name, c.cert_no,
                      c.valid_from, c.valid_to
               FROM participants p
               JOIN participant_certs c ON c.participant_key=p.participant_key
               ORDER BY p.participant_key"""
        ).fetchall()
        expired_subjects, valid_subjects = [], []
        for cr in cert_rows:
            st = cert_state(cr)
            bucket = {
                "participant_key": cr["participant_key"],
                "participant_name": cr["participant_name"],
                "cert_no": cr["cert_no"],
                "cert_valid_to": cr["valid_to"],
                "cert_days_left": st["days_left"],
            }
            (valid_subjects if st["cert_valid"] else expired_subjects).append(bucket)
        release_stat = conn.execute(
            """SELECT COUNT(*) c, MAX(created_at) latest
               FROM gate_release_records WHERE period_id=?""",
            (period_id,),
        ).fetchone()
        shadow_pending = conn.execute(
            "SELECT COUNT(*) c FROM cert_reject_shadow WHERE period_id=? AND shadow_status='pending'",
            (period_id,),
        ).fetchone()["c"]
        cert_gate = {
            "valid_subject_count": len(valid_subjects),
            "expired_subject_count": len(expired_subjects),
            "expired_subjects": expired_subjects,
            "valid_subjects": valid_subjects,
            "formal_release_count": release_stat["c"],
            "latest_release_at": release_stat["latest"],
            "pending_shadow_count": shadow_pending,
        }
    return {
        "period": dict(per),
        "gate_state": gate["state"] if gate else "open",
        "congestion_locked": bool(lock and lock["locked"]),
        "latest_snapshot": dict(snap) if snap else None,
        "formal_settlement_mwh": formal_sum,
        "cert_gate": cert_gate,
    }