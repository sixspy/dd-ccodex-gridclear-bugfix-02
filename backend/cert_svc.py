"""机组主体证书服务（gridclear-bugfix-02）。

职责边界（证书栏假通与放行脏行分模块，禁单点救齐）：
- 主体证书有效期的读取、判定与补证（``participant_certs``）；
- 证书有效期栏与主体/机组的联查模型；
- 补证（renew）时在**同一事务**内把乙路径的影子拒放意图结案，
  并原子写入「证书过期拒放」审计。

闸口放行事务与互斥键在 ``gates_svc`` 中实现；本模块只提供证书事实与判定。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from auth import AuthHeader, require_dispatcher, require_user
from db import connect, now_iso, write_audit

router = APIRouter(tags=["cert"])

# 审计动作名（同时登记进 audit_svc 的出清动作聚合集）
ACTION_CERT_RELEASE = "证书核验放行"
ACTION_CERT_REJECT = "证书过期拒放"
ACTION_MUTEX_LOSER = "过期放行互斥败方"

# 「过期放行互斥」键段名：独立键表 cert_gate_mutex，不与 row_locks 混用
MUTEX_KIND = "过期放行互斥"
MUTEX_KEY_PREFIX = "gc_b02:过期放行互斥"


def mutex_key_for(period_id: int, participant_key: str) -> str:
    """同一时段 + 同一主体的证书放行共用一个互斥键。"""
    return f"{MUTEX_KEY_PREFIX}:period:{period_id}:subject:{participant_key}"


def cert_state(cert_row: Any | None, on_date: date | None = None) -> dict[str, Any]:
    """把 participant_certs 行（或 None）折算成证书有效性状态。"""
    today = on_date or date.today()
    if cert_row is None:
        return {
            "found": False,
            "cert_no": None,
            "valid_from": None,
            "valid_to": None,
            "cert_valid": False,
            "cert_expired": False,
            "cert_not_yet_valid": False,
            "reason": "cert_missing",
            "reason_text": "主体未登记交易证书",
            "days_left": None,
        }
    valid_from = date.fromisoformat(cert_row["valid_from"])
    valid_to = date.fromisoformat(cert_row["valid_to"])
    is_valid = valid_from <= today <= valid_to
    expired = today > valid_to
    not_yet_valid = today < valid_from
    if is_valid:
        reason, reason_text = "ok", f"证书有效（至 {cert_row['valid_to']}）"
    elif expired:
        reason, reason_text = "cert_expired", f"证书已过期（有效期至 {cert_row['valid_to']}）"
    else:
        reason, reason_text = "cert_not_yet_valid", f"证书尚未生效（{cert_row['valid_from']} 起）"
    return {
        "found": True,
        "cert_no": cert_row["cert_no"],
        "valid_from": cert_row["valid_from"],
        "valid_to": cert_row["valid_to"],
        "cert_valid": is_valid,
        "cert_expired": expired,
        "cert_not_yet_valid": not_yet_valid,
        "reason": reason,
        "reason_text": reason_text,
        "days_left": (valid_to - today).days,
    }


def get_cert(conn, participant_key: str):
    return conn.execute(
        "SELECT * FROM participant_certs WHERE participant_key=?", (participant_key,)
    ).fetchone()


def reject_detail(participant_key: str, state: dict[str, Any], context: str) -> str:
    return (
        f"主体 {participant_key} {state['reason_text']}，"
        f"{context}被申报闸拒绝（gridclear-bugfix-02：证书过期主体禁过申报闸）"
    )


class RenewCertIn(BaseModel):
    participant_key: str
    cert_no: str
    valid_from: str
    valid_to: str
    issuer: str | None = ""


@router.get("/api/certificates")
def list_certificates(authorization: AuthHeader):
    """证书有效期栏数据源：证书联查主体名称/类别/在册状态。"""
    require_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            """SELECT c.*, p.participant_name, p.category, p.status AS participant_status
               FROM participant_certs c
               JOIN participants p ON p.participant_key=c.participant_key
               ORDER BY c.participant_key"""
        ).fetchall()
        items = []
        for r in rows:
            item = dict(r)
            item.update(cert_state(r))
            items.append(item)
    return {"items": items}


@router.post("/api/certificates/renew")
def renew_certificate(body: RenewCertIn, authorization: AuthHeader):
    """补证（dispatcher）：更新证书有效期，并在同一事务内原子结案影子拒放。

    乙写法闭环：过期放行意图此前只落在 cert_reject_shadow（pending）；
    补证提交时，服务端在**同一个事务**里把每条待结影子置为
    rejection_audited 并写入「证书过期拒放」审计——补证后原子记拒放审计。
    """
    user = require_dispatcher(authorization)
    # 日期格式校验（非法日期直接 422 由 pydantic/解析给出 400 语义）
    try:
        date.fromisoformat(body.valid_from)
        date.fromisoformat(body.valid_to)
    except ValueError as exc:
        raise HTTPException(400, "证书有效期日期必须为 YYYY-MM-DD") from exc
    if body.valid_to < body.valid_from:
        raise HTTPException(400, "证书有效期止日不得早于起日")

    with connect() as conn:
        participant = conn.execute(
            "SELECT participant_key, participant_name FROM participants WHERE participant_key=?",
            (body.participant_key,),
        ).fetchone()
        if not participant:
            raise HTTPException(404, f"市场主体不存在: {body.participant_key}")

        conn.execute(
            """INSERT INTO participant_certs(participant_key,cert_no,valid_from,valid_to,issuer,updated_by,updated_at)
               VALUES (?,?,?,?,?,?,?)
               ON CONFLICT(participant_key) DO UPDATE SET
                 cert_no=excluded.cert_no,
                 valid_from=excluded.valid_from,
                 valid_to=excluded.valid_to,
                 issuer=excluded.issuer,
                 updated_by=excluded.updated_by,
                 updated_at=excluded.updated_at""",
            (
                body.participant_key,
                body.cert_no,
                body.valid_from,
                body.valid_to,
                body.issuer or "",
                user,
                now_iso(),
            ),
        )

        shadows = conn.execute(
            """SELECT * FROM cert_reject_shadow
               WHERE participant_key=? AND shadow_status='pending'
               ORDER BY id""",
            (body.participant_key,),
        ).fetchall()
        audited = 0
        ts = now_iso()
        for sh in shadows:
            conn.execute(
                """UPDATE cert_reject_shadow
                   SET shadow_status='rejection_audited', resolved_at=?, resolved_by=?
                   WHERE id=?""",
                (ts, user, sh["id"]),
            )
            write_audit(
                conn,
                user,
                ACTION_CERT_REJECT,
                f"participant:{body.participant_key}",
                {
                    "shadow_id": sh["id"],
                    "period_id": sh["period_id"],
                    "unit_code": sh["unit_code"],
                    "reason": sh["reason"],
                    "cert_no": sh["cert_no"],
                    "cert_valid_to": sh["cert_valid_to"],
                    "renewed_cert_no": body.cert_no,
                    "renewed_valid_to": body.valid_to,
                    "atomic_after_renewal": True,
                },
            )
            audited += 1

        cert_row = get_cert(conn, body.participant_key)
        state = cert_state(cert_row)
        write_audit(
            conn,
            user,
            "主体补证",
            f"participant:{body.participant_key}",
            {"cert_no": body.cert_no, "valid_from": body.valid_from, "valid_to": body.valid_to,
             "audited_shadows": audited},
        )
        conn.commit()

    return {
        "ok": True,
        "participant_key": body.participant_key,
        "cert": {k: state[k] for k in ("cert_no", "valid_from", "valid_to", "cert_valid", "cert_expired", "reason")},
        "audited_shadows": audited,
    }
