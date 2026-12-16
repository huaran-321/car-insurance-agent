"""老用户历史保单（契约 B5 / 10 号接口）。

价值：C 的 `query_last_year_plan` 工具调它，用户说"给冀A88888续保"就能直接带出
上年方案 + NCD + 是否脱保，省掉一轮信息收集（M3 的"续保捷径"）。
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy.orm import Session

from ...shared import error_codes, timeutil
from ...shared.envelope import BizError
from ..models import HistoryPolicy
from ..pricing import rates
from . import base as b


def query(db: Session, plate: Optional[str] = None, vin: Optional[str] = None) -> dict:
    if not plate and not vin:
        raise BizError(error_codes.PARAM_ERROR, "plate 与 vin 至少提供一个")
    row = b.find_history(db, (plate or "").upper().strip() or None, vin)
    if row is None:
        return {
            "found": False,
            "plate": plate,
            "vin": vin,
            "message": "未查到上年保单，按新保流程收集信息",
            "last_year": None,
        }

    data = b.history_public(row)
    expired = timeutil.parse_dt(row.expired_date)
    gap_days = (timeutil.now() - expired).days if expired else None
    needs_inspection = gap_days is not None and gap_days > rates.UW_LAPSE_DAYS_FOR_INSPECTION
    days_to_expire = (-gap_days) if gap_days is not None else None

    suggestion = {
        "insurer_id": row.insurer_id,
        "items": data["items"],
        "codes": [i.get("code") for i in data["items"] if isinstance(i, dict)],
        "reason": "沿用上年方案续保（可告诉用户改三者保额或加医保外）",
    }

    return {
        "found": True,
        "plate": row.plate,
        "vin": row.vin,
        "last_year": data,
        "suggestion": suggestion,
        "lapse": {
            "expired_date": data["expired_date"],
            "gap_days": gap_days,
            "needs_inspection": needs_inspection,
            "days_to_expire": days_to_expire,
            "text": (
                f"已脱保 {gap_days} 天，需验车（超过 3 天）"
                if needs_inspection
                else f"上年保单还有 {days_to_expire} 天到期，正常续保"
                if days_to_expire and days_to_expire >= 0
                else "上年保单已到期但未超 3 天，可直接续保"
            ),
        },
        "ncd_text": (
            f"上年出险 {row.claims} 次，商业 NCD {row.ncd / 100:.2f}"
            if row.claims
            else f"上年未出险，商业 NCD {row.ncd / 100:.2f}（连续未出险可低至 0.60）"
        ),
    }


def list_all(db: Session, limit: int = 50) -> dict:
    rows = db.query(HistoryPolicy).limit(limit).all()
    return {"items": [b.history_public(r) for r in rows], "count": len(rows)}
