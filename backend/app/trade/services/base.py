"""交易服务公共件：查保司、车型库、上年在保信息、序列化。

service 层全部是"同步函数 + 显式传 Session"，不依赖 FastAPI，原因：
1. C 可以在自己的事务里直接调（一次 commit 到底，避免半截数据）；
2. HTTP 层只是薄壳，独立启动 / 进程内调用 / 脚本批量跑都用同一份逻辑。
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...shared import coverage_codes, error_codes, timeutil
from ...shared.envelope import BizError
from ...shared.money import D, fmt, fmt_cents, from_cents, to_cents
from ..models import BasePremium, HistoryPolicy, Insurer, Quote
from ..pricing import rates


# --------------------------------------------------------------------------- #
# ID
# --------------------------------------------------------------------------- #
def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


# --------------------------------------------------------------------------- #
# 查询
# --------------------------------------------------------------------------- #
def get_insurer(db: Session, insurer_id: str) -> Insurer:
    row = db.get(Insurer, (insurer_id or "").strip())
    if row is None:
        raise BizError(error_codes.NOT_FOUND, f"保司不存在：{insurer_id}（可调 GET /api/insurers 获取）")
    if not row.enabled:
        raise BizError(error_codes.STATE_CONFLICT, f"保司 {row.name} 暂未开通在线报价")
    return row


def insurer_public(row: Insurer) -> dict:
    lo, hi = row.coeff_range()
    return {
        "id": row.id,
        "name": row.name,
        "short_name": row.short_name or row.name,
        "aliases": [a for a in (row.aliases or "").split("/") if a],
        "coeff_range": [f"{lo:.2f}", f"{hi:.2f}"],
    }


def insurer_dict(row: Insurer) -> dict:
    """给定价引擎的扁平结构。"""
    return {
        "id": row.id,
        "name": row.name,
        "coeff_min": row.coeff_min,
        "coeff_max": row.coeff_max,
        "short_name": row.short_name,
    }


def load_base_map(db: Session) -> dict[str, tuple[int, int, int]]:
    rows = db.scalars(select(BasePremium)).all()
    return {r.model: (r.base_cents, r.purchase_price, r.displacement) for r in rows}


def list_insurers(db: Session, keyword: Optional[str] = None) -> list[dict]:
    stmt = select(Insurer).where(Insurer.enabled == 1).order_by(Insurer.sort_no, Insurer.id)
    rows = list(db.scalars(stmt))
    if keyword:
        kw = keyword.strip()
        rows = [
            r
            for r in rows
            if kw in r.name or kw in (r.short_name or "") or kw in (r.aliases or "") or kw in r.id
        ]
    return [insurer_public(r) for r in rows]


# --------------------------------------------------------------------------- #
# 上年在保信息
# --------------------------------------------------------------------------- #
def find_history(db: Session, plate: Optional[str], vin: Optional[str]) -> Optional[HistoryPolicy]:
    if plate:
        row = db.scalars(
            select(HistoryPolicy).where(HistoryPolicy.plate == plate.upper()).order_by(HistoryPolicy.id.desc())
        ).first()
        if row:
            return row
    if vin:
        return db.scalars(
            select(HistoryPolicy).where(HistoryPolicy.vin == vin).order_by(HistoryPolicy.id.desc())
        ).first()
    return None


def history_public(row: HistoryPolicy) -> dict:
    items = json.loads(row.year_items_json) if row.year_items_json else []
    return {
        "plate": row.plate,
        "vin": row.vin,
        "holder_name": row.holder_name,
        "insured_name": row.insured_name,
        "insurer": row.insurer_id,
        "policy_no": row.policy_no,
        "items": items,
        "claims": row.claims,
        "ncd": f"{row.ncd / 100:.2f}",
        "violation": row.violation,
        "expired_date": timeutil.iso(row.expired_date),
        "model": row.model,
        "purchase_price": row.purchase_price,
        "register_date": row.register_date.strftime("%Y-%m-%d") if row.register_date else None,
        "seat_count": row.seat_count,
        "use_nature": row.use_nature,
        "remark": row.remark,
    }


def resolve_last_year(
    db: Session, plate: Optional[str], vin: Optional[str], override: Any = None
) -> dict:
    """优先用 C 传的 last_year，否则查历史保单（老用户续保捷径）。"""
    if override:
        data = override.model_dump(exclude_none=True) if hasattr(override, "model_dump") else dict(override)
        if data:
            return data
    row = find_history(db, plate, vin)
    if row is None:
        return {}
    data = {
        "claims": row.claims,
        "ncd": row.ncd,
        "violation": row.violation,
        "insurer": row.insurer_id,
        "policy_no": row.policy_no,
        "expired_date": timeutil.iso(row.expired_date),
    }
    return data


# --------------------------------------------------------------------------- #
# 序列化
# --------------------------------------------------------------------------- #
def quote_items_public(raw_items: Any) -> list[dict]:
    items = json.loads(raw_items) if isinstance(raw_items, str) else list(raw_items or [])
    out = []
    for it in items:
        out.append(
            {
                "code": it.get("code"),
                "coverage": it.get("coverage") or coverage_codes.name_of(it.get("code", "")),
                "category": it.get("category"),
                "amount": it.get("amount"),
                "premium": it.get("premium") or fmt_cents(it.get("premium_cents", 0)),
                "note": it.get("note", ""),
            }
        )
    return out


def is_expired(valid_until) -> bool:  # noqa: ANN001
    dt = valid_until
    if dt is None:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timeutil.TZ)
    return dt < timeutil.now()


def quote_public(row: Quote, request_base=None) -> dict:  # noqa: ANN001
    items = quote_items_public(row.items_json)
    total = fmt_cents(row.total_cents)
    jqx = next((i["premium"] for i in items if i["code"] == "jqx"), "0.00")
    commercial = fmt(
        sum((D(i["premium"]) for i in items if i.get("category") in ("commercial", "addon")), D(0))
    )
    tax = next((i["premium"] for i in items if i["code"] == "cct"), "0.00")
    insurer_name = ""
    try:
        insurer_info = json.loads(row.calc_json or "{}").get("insurer", {})
        insurer_name = insurer_info.get("name", "")
    except Exception:  # noqa: BLE001
        insurer_info = {}
    return {
        "quote_id": row.id,
        "insurer": {"id": row.insurer_id, "name": insurer_name or row.insurer_id},
        "plate": row.plate,
        "items": items,
        "total": total,
        "premium_breakdown": {"jqx": jqx, "commercial": commercial, "tax": tax},
        "valid_until": timeutil.iso(row.valid_until),
        "start_date": (json.loads(row.request_json).get("start_date") if row.request_json else None),
        "status": row.status,
        "expired": is_expired(row.valid_until),
        "calc": json.loads(row.calc_json) if row.calc_json else None,
        "created_at": timeutil.iso(row.created_at),
    }


def dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, separators=(",", ":"))


def item_premium_cents(premium) -> int:  # noqa: ANN001
    return to_cents(premium)


def cents_of(value) -> int:  # noqa: ANN001
    return to_cents(value)


__all__ = [
    "new_id",
    "get_insurer",
    "insurer_public",
    "insurer_dict",
    "load_base_map",
    "list_insurers",
    "find_history",
    "history_public",
    "resolve_last_year",
    "quote_items_public",
    "quote_public",
    "is_expired",
    "dump",
    "item_premium_cents",
    "from_cents",
    "rates",
]
