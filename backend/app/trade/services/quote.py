"""报价服务（契约 B2 / 12/13/14/34 号接口）。

一次 calculate 做四件事：
1. 校验（起保日、保司、险种代码、保额）
2. 定价引擎算钱（pricing.engine，纯函数）
3. 落库 plan + plan_items + quote，状态为 **draft 暂存**（不是正式报价单）
4. 写审计事件 quote（契约 13.2 的强制义务）

暂存语义见 services/lifecycle.py：
- 报价只写 draft，用户下单才转 ordered（锁价），支付成功才收口；
- 支付成功时同一台车上的其它 draft 全部物理删除，库最终只剩被支付的那一单；
- 没人支付的 draft 超过 TRADE_DRAFT_TTL_HOURS（默认 24h）会被自动扫掉。
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...shared import audit, error_codes, timeutil
from ...shared.envelope import BizError
from ...shared.money import to_cents
from ..models import Plan, PlanItem, Quote, Vehicle
from ..pricing import engine, rates
from ..schemas import CompareRequest, QuoteRequest
from . import base as b
from . import lifecycle


def _validate_start_date(start_date: str):
    dt = timeutil.parse_dt(start_date)
    if dt is None:
        raise BizError(error_codes.PARAM_ERROR, "start_date 格式非法，应为 2026-11-10 或 ISO8601")
    if dt.date() < timeutil.today():
        raise BizError(error_codes.BIZ_VALIDATION_FAILED, "起保日不能早于今天（CP-026）")
    if dt.date() > timeutil.today() + timedelta(days=90):
        raise BizError(error_codes.BIZ_VALIDATION_FAILED, "起保日超出 90 天范围，请重新确认")
    return dt


def _upsert_vehicle(db: Session, req: QuoteRequest) -> None:
    plate = req.vehicle.plate_normalized
    row = db.scalars(select(Vehicle).where(Vehicle.plate == plate)).first()
    reg = timeutil.parse_dt(req.vehicle.register_date)
    if row is None:
        row = Vehicle(plate=plate)
        db.add(row)
    row.vin = req.vehicle.vin or row.vin
    row.model = req.vehicle.model or row.model
    row.register_date = reg or row.register_date
    row.use_nature = req.vehicle.use_nature or row.use_nature
    row.is_new_energy = 1 if req.vehicle.is_new_energy else 0
    row.seat_count = req.vehicle.seat_count or row.seat_count
    row.purchase_price = req.vehicle.purchase_price or row.purchase_price or 0
    row.displacement = req.vehicle.displacement or row.displacement
    db.flush()


def _persist(
    db: Session,
    *,
    req: QuoteRequest,
    insurer,
    result: engine.PricingResult,
    plan: Optional[Plan] = None,
) -> Quote:
    if plan is None:
        plan = Plan(
            id=b.new_id("pl"),
            session_id=req.session_id,
            insurer_id=insurer.id,
            status="quoted",
            vehicle_plate=req.vehicle.plate_normalized,
            items_json=b.dump([i.to_public() for i in result.items]),
        )
        db.add(plan)
        db.flush()
    else:
        plan.status = "quoted"
        plan.items_json = b.dump([i.to_public() for i in result.items])
        # 刷新报价时清掉旧明细，避免 plan_items 越滚越多
        for old_item in db.scalars(select(PlanItem).where(PlanItem.plan_id == plan.id)).all():
            db.delete(old_item)
        db.flush()

    for it in result.items:
        db.add(
            PlanItem(
                plan_id=plan.id,
                code=it.code,
                amount=it.amount,
                premium_cents=to_cents(it.premium),
            )
        )

    now = timeutil.now()
    quote = Quote(
        id=b.new_id("q"),
        plan_id=plan.id,
        session_id=req.session_id,
        insurer_id=insurer.id,
        plate=req.vehicle.plate_normalized,
        total_cents=to_cents(result.total),
        items_json=b.dump([i.to_public() for i in result.items]),
        request_json=b.dump(req.model_dump(mode="json")),
        vehicle_json=b.dump(req.vehicle.model_dump(mode="json")),
        holder_json=b.dump(req.holder.model_dump(mode="json")) if req.holder else None,
        insured_json=b.dump(req.insured.model_dump(mode="json")) if req.insured else None,
        calc_json=b.dump({**result.calc, "warnings": result.warnings}),
        status=lifecycle.DRAFT,  # 暂存：支付成功后才收口为正式记录
        valid_until=now + timedelta(hours=rates.QUOTE_VALID_HOURS),
        created_at=now,
    )
    db.add(quote)
    db.flush()
    return quote


def calculate(
    db: Session,
    req: QuoteRequest,
    *,
    request_id: Optional[str] = None,
    plan: Optional[Plan] = None,
    event_type: str = "quote",
) -> dict:
    """单保司报价。返回契约 12 号接口的 data。"""
    _validate_start_date(req.start_date)
    lifecycle.purge_stale(db)  # 兜底清理：超过 TTL 的暂存报价
    insurer = b.get_insurer(db, req.insurer_id)
    base_map = b.load_base_map(db)
    last_year = b.resolve_last_year(
        db, req.vehicle.plate_normalized, req.vehicle.vin, req.last_year
    )

    result = engine.calculate(
        vehicle=req.vehicle.model_dump(mode="json"),
        plan_items=[i.model_dump() for i in req.plan_items],
        insurer=b.insurer_dict(insurer),
        start_date=req.start_date,
        last_year=last_year,
        base_map=base_map,
    )

    if not req.vehicle.purchase_price:
        hit = next((v for k, v in base_map.items() if k and k in (req.vehicle.model or "")), None)
        if hit:
            req.vehicle.purchase_price = hit[1] or None

    _upsert_vehicle(db, req)
    quote = _persist(db, req=req, insurer=insurer, result=result, plan=plan)

    payload = b.quote_public(quote)
    payload["warnings"] = result.warnings
    payload["explain"] = engine.explain(result)

    audit.emit(
        event_type,
        actor="trade",
        session_id=req.session_id,
        request_id=request_id or req.request_id,
        db=db,
        summary=f"报价 {insurer.short_name or insurer.name} {req.vehicle.plate_normalized} 合计 {payload['total']} 元",
        detail={
            "quote_id": quote.id,
            "insurer_id": insurer.id,
            "total": payload["total"],
            "item_count": len(payload["items"]),
            "codes": [i["code"] for i in payload["items"]],
            "factors": result.calc.get("factors"),
            "warnings": result.warnings,
        },
    )
    return payload


def compare(
    db: Session,
    req: CompareRequest,
    *,
    request_id: Optional[str] = None,
) -> dict:
    """多保司比价：同一车、同一方案，逐家算下来按价格升序。"""
    _validate_start_date(req.start_date)
    lifecycle.purge_stale(db)  # 兜底清理：超过 TTL 的暂存报价
    insurer_ids = list(dict.fromkeys(req.insurer_ids or rates.DEFAULT_COMPARE_INSURERS))
    if not insurer_ids:
        raise BizError(error_codes.PARAM_ERROR, "insurer_ids 不能为空")
    if len(insurer_ids) > 12:
        raise BizError(error_codes.PARAM_ERROR, "单次比价最多 12 家保司")

    quotes: list[dict] = []
    failed: list[dict] = []
    base_map = b.load_base_map(db)
    last_year = b.resolve_last_year(
        db, req.vehicle.plate_normalized, req.vehicle.vin, req.last_year
    )
    for iid in insurer_ids:
        try:
            insurer = b.get_insurer(db, iid)
            result = engine.calculate(
                vehicle=req.vehicle.model_dump(mode="json"),
                plan_items=[i.model_dump() for i in req.plan_items],
                insurer=b.insurer_dict(insurer),
                start_date=req.start_date,
                last_year=last_year,
                base_map=base_map,
            )
            sub = req.model_copy(update={"insurer_id": iid})
            if not sub.vehicle.purchase_price:
                hit = next((v for k, v in base_map.items() if k and k in (sub.vehicle.model or "")), None)
                if hit:
                    sub.vehicle.purchase_price = hit[1] or None
            quote = _persist(db, req=sub, insurer=insurer, result=result)
            item = b.quote_public(quote)
            item["warnings"] = result.warnings
            quotes.append(item)
        except BizError as exc:
            failed.append({"insurer_id": iid, "code": exc.code, "msg": exc.msg})

    if not quotes:
        raise BizError(error_codes.BIZ_VALIDATION_FAILED, "所有保司报价均失败：" + "；".join(f["msg"] for f in failed))

    quotes.sort(key=lambda q: float(q["total"]))
    for idx, q in enumerate(quotes):
        q["rank"] = idx + 1
        q["is_lowest"] = idx == 0

    best = quotes[0]
    audit.emit(
        "quote",
        actor="trade",
        session_id=req.session_id,
        request_id=request_id or req.request_id,
        db=db,
        summary=f"比价 {req.vehicle.plate_normalized} {len(quotes)} 家，最低 {best['insurer']['name']} {best['total']} 元",
        detail={
            "plate": req.vehicle.plate_normalized,
            "insurer_ids": insurer_ids,
            "quote_ids": [q["quote_id"] for q in quotes],
            "lowest": {"insurer_id": best["insurer"]["id"], "total": best["total"]},
            "failed": failed,
        },
    )
    return {
        "plate": req.vehicle.plate_normalized,
        "quotes": quotes,
        "failed": failed,
        "lowest": {
            "quote_id": best["quote_id"],
            "insurer": best["insurer"],
            "total": best["total"],
        },
        "count": len(quotes),
    }


def get(db: Session, quote_id: str) -> dict:
    row = db.get(Quote, quote_id)
    if row is None:
        raise BizError(error_codes.NOT_FOUND, f"报价单不存在：{quote_id}")
    data = b.quote_public(row)
    if data["expired"] and row.status in (lifecycle.ACTIVE, lifecycle.DRAFT):
        row.status = lifecycle.EXPIRED
        db.flush()
        data["status"] = "expired"
    return data


def refresh(db: Session, quote_id: str, *, request_id: Optional[str] = None) -> dict:
    """34 号接口：过期报价按原方案重算，返回新 quote_id。"""
    old = db.get(Quote, quote_id)
    if old is None:
        raise BizError(error_codes.NOT_FOUND, f"报价单不存在：{quote_id}")
    if not b.is_expired(old.valid_until) and old.status in (lifecycle.ACTIVE, lifecycle.DRAFT):
        # 未过期也允许刷新（保司调价场景），但提示
        pass
    try:
        req = QuoteRequest.model_validate(json.loads(old.request_json))
    except Exception as exc:  # noqa: BLE001
        raise BizError(error_codes.INTERNAL_ERROR, "原报价请求已损坏，无法刷新，请重新报价") from exc
    req.session_id = old.session_id or req.session_id
    plan = db.get(Plan, old.plan_id)
    data = calculate(db, req, request_id=request_id, plan=plan, event_type="quote_refresh")
    old.status = lifecycle.EXPIRED
    data["refreshed_from"] = quote_id
    return data
