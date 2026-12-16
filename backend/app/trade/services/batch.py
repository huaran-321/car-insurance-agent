"""批量报价（契约 B5 / 30 号接口）。

两种入参，二选一（这就是"和 C 拼起来"的关键）：
1. body 里带 items：C 从会话域把每台车的 vehicle/plan_items 组装好丢过来（推荐，零耦合）；
2. body 为空：B 尝试读 C 的 batch_items + sessions 表自取（表结构见契约 6.1），
   读不到就明确报错，让 C 传 items —— 不猜、不静默失败。

逐台独立事务边界由调用方控制：这里只 flush，不 commit，一辆失败不影响其他车。
"""

from __future__ import annotations

from typing import Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from ...shared import audit, error_codes, timeutil
from ...shared.envelope import BizError
from ..schemas import BatchQuoteItem, BatchQuoteRequest, QuoteRequest
from . import base as b
from . import quote as quote_svc


def _items_from_c_domain(db: Session, batch_id: str) -> list[dict]:
    """尝试从 C 的会话域表取出批次车辆（可选路径）。"""
    try:
        rows = db.execute(
            text(
                """
                SELECT bi.plate, bi.session_id
                FROM batch_items bi
                WHERE bi.batch_id = :bid
                """
            ),
            {"bid": batch_id},
        ).mappings().all()
    except Exception as exc:  # noqa: BLE001
        raise BizError(
            error_codes.PARAM_ERROR,
            "未提供 items，且读取不到会话域的 batch_items 表；请由 C 组装 items 后调用",
        ) from exc
    return [{"plate": r["plate"], "session_id": r["session_id"]} for r in rows]


def quote_batch(
    db: Session,
    batch_id: str,
    req: BatchQuoteRequest,
    *,
    request_id: Optional[str] = None,
) -> dict:
    items = list(req.items or [])
    if not items:
        # 只有 plate/session_id 时缺 vehicle/plan_items，无法算价，直接说明
        rows = _items_from_c_domain(db, batch_id)
        if rows:
            raise BizError(
                error_codes.PARAM_ERROR,
                f"已找到批次 {batch_id} 的 {len(rows)} 台车，但缺少 vehicle/plan_items，"
                "请由 C 补齐车辆信息后传入 items",
            )
        raise BizError(error_codes.PARAM_ERROR, "items 为空，无法批量报价")

    results: list[dict] = []
    ok_count = 0
    fail_count = 0
    total_amount = 0.0

    for item in items:
        try:
            sub = QuoteRequest(
                vehicle=item.vehicle,
                plan_items=item.plan_items,
                insurer_id=(item.insurer_ids or ["picc"])[0],
                start_date=item.start_date or timeutil.today_str(),
                session_id=item.session_id,
                last_year=item.last_year,
            )
            data = quote_svc.calculate(db, sub, request_id=request_id)
            ok_count += 1
            total_amount += float(data["total"])
            results.append(
                {
                    "plate": item.plate,
                    "session_id": item.session_id,
                    "status": "ok",
                    "quote_id": data["quote_id"],
                    "insurer": data["insurer"],
                    "total": data["total"],
                    "valid_until": data["valid_until"],
                }
            )
        except BizError as exc:
            fail_count += 1
            results.append(
                {
                    "plate": item.plate,
                    "session_id": item.session_id,
                    "status": "failed",
                    "code": exc.code,
                    "msg": exc.msg,
                }
            )
        except Exception as exc:  # noqa: BLE001
            fail_count += 1
            results.append(
                {
                    "plate": item.plate,
                    "session_id": item.session_id,
                    "status": "failed",
                    "code": error_codes.INTERNAL_ERROR,
                    "msg": str(exc)[:200],
                }
            )

    audit.emit(
        "batch_advance",
        actor="trade",
        batch_id=batch_id,
        request_id=request_id,
        db=db,
        summary=f"批量报价 {batch_id}：成功 {ok_count} / 失败 {fail_count}",
        detail={
            "batch_id": batch_id,
            "action": "quote",
            "total": len(items),
            "ok": ok_count,
            "failed": fail_count,
            "plates": [i.plate for i in items][:50],
        },
    )
    return {
        "batch_id": batch_id,
        "total": len(items),
        "ok": ok_count,
        "failed": fail_count,
        "amount_sum": f"{total_amount:.2f}",
        "items": results,
    }
