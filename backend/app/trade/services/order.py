"""订单与支付（契约 B4 / 17~20、37 号接口）。

幂等设计（契约 9.3）：
- 一个 quote_id 只能下一单：orders.quote_id 唯一约束 + 重复请求返回同一单（不是报错）；
- /payment/callback 按 (order_id, status) 幂等：重复回调返回首次结果，不重复出单；
- 支付令牌 pay_token：模拟支付页带着它回调，防止随便 curl 一下就把单标成已支付。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...shared import audit, error_codes, timeutil
from ...shared.base_url import pay_url
from ...shared.envelope import BizError
from ...shared.money import fmt_cents
from ..models import Order, Payment, Policy, Quote, Underwriting
from ..schemas import OrderRequest, PaymentCallbackRequest
from . import base as b
from . import lifecycle
from . import policy as policy_svc
from . import underwriting as uw_svc


def create(
    db: Session,
    req: OrderRequest,
    *,
    request_id: Optional[str] = None,
    base_request=None,  # noqa: ANN001
) -> dict:
    quote = db.get(Quote, req.quote_id)
    if quote is None:
        raise BizError(error_codes.NOT_FOUND, f"报价单不存在：{req.quote_id}")

    existing = db.scalars(select(Order).where(Order.quote_id == quote.id)).first()
    if existing and existing.status != "cancelled":
        # 幂等：同一报价单重复下单，返回已有订单（不报错，前端双击无感）
        return _public(existing, quote, base_request, cached=True)
    if existing and existing.status == "cancelled":
        # 取消过的单不能"永久占位"：quote_id 唯一，无法另建新单，直接复活原单重新开放支付
        existing.status = "pending"
        existing.pay_token = _token(quote.id, req.session_id)
        existing.payment_url = pay_url(existing.id, base_request)
        existing.cancelled_at = None
        quote.status = lifecycle.ORDERED
        db.flush()
        return _public(existing, quote, base_request, cached=True)

    if b.is_expired(quote.valid_until):
        quote.status = "expired"
        db.flush()
        raise BizError(error_codes.STATE_CONFLICT, "报价已过期（>24h），请重新报价后下单（34 号接口）")

    uw: Optional[Underwriting] = None
    if req.underwriting_id:
        uw = db.get(Underwriting, req.underwriting_id)
        if uw is None:
            raise BizError(error_codes.NOT_FOUND, f"核保记录不存在：{req.underwriting_id}")
        if uw.quote_id != quote.id:
            raise BizError(error_codes.STATE_CONFLICT, "核保记录与报价单不匹配")
    else:
        uw = uw_svc.latest_pass(db, quote.id)
    if uw is None or uw.status != "pass":
        raise BizError(
            error_codes.STATE_CONFLICT,
            "核保未通过，不能创建订单"
            + (f"（当前状态：{uw.status}，{uw.reason or ''}）" if uw else "（尚未提交核保）"),
        )

    order = Order(
        id=b.new_id("o"),
        quote_id=quote.id,
        underwriting_id=uw.id,
        session_id=req.session_id or quote.session_id,
        user_id=req.user_id,
        plate=quote.plate,
        amount_cents=quote.total_cents,
        status="pending",
        pay_token=_token(quote.id, req.session_id),
    )
    order.payment_url = pay_url(order.id, base_request)
    db.add(order)
    quote.status = lifecycle.ORDERED  # 锁价：从此不再被草稿清理扫到
    db.flush()

    audit.emit(
        "order_created",
        actor="trade",
        session_id=order.session_id,
        request_id=request_id or req.request_id,
        db=db,
        summary=f"创建订单 {order.id} {order.plate} {fmt_cents(order.amount_cents)} 元",
        detail={
            "order_id": order.id,
            "quote_id": quote.id,
            "underwriting_id": uw.id,
            "amount": fmt_cents(order.amount_cents),
            "payment_url": order.payment_url,
        },
    )
    return _public(order, quote, base_request)


def _token(quote_id: str, session_id: Optional[str]) -> str:
    raw = f"{quote_id}:{session_id}:{secrets.token_hex(8)}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def pay(
    db: Session,
    order_id: str,
    *,
    request_id: Optional[str] = None,
    base_request=None,  # noqa: ANN001
) -> dict:
    order = db.get(Order, order_id)
    if order is None:
        raise BizError(error_codes.NOT_FOUND, f"订单不存在：{order_id}")
    if order.status == "paid":
        raise BizError(error_codes.STATE_CONFLICT, "订单已支付，无需重复支付")
    if order.status == "cancelled":
        raise BizError(error_codes.STATE_CONFLICT, "订单已取消，请重新下单")
    order.payment_url = pay_url(order.id, base_request)
    db.flush()
    return {
        "order_id": order.id,
        "amount": fmt_cents(order.amount_cents),
        "status": order.status,
        "payment_url": order.payment_url,
        "pay_token": order.pay_token,
        "expires_hint": "模拟支付页，点「支付成功」即回调 /api/payment/callback",
    }


def callback(
    db: Session,
    req: PaymentCallbackRequest,
    *,
    request_id: Optional[str] = None,
    base_request=None,  # noqa: ANN001
) -> dict:
    order = db.get(Order, req.order_id)
    if order is None:
        raise BizError(error_codes.NOT_FOUND, f"订单不存在：{req.order_id}")
    if order.pay_token and req.token and req.token != order.pay_token:
        raise BizError(error_codes.FORBIDDEN, "支付回调令牌校验失败")
    if not req.token and order.pay_token:
        raise BizError(error_codes.PARAM_ERROR, "缺少支付令牌 token")

    normalized = "paid" if req.status in ("success", "paid") else req.status

    # 幂等：已支付 -> 直接回首次结果
    if order.status == "paid":
        pol = db.scalars(select(Policy).where(Policy.order_id == order.id)).first()
        return {
            "order_id": order.id,
            "status": "paid",
            "amount": fmt_cents(order.amount_cents),
            "policy_no": pol.policy_no if pol else None,
            "pdf_url": policy_svc.public(pol, base_request)["pdf_url"] if pol else None,
            "idempotent": True,
        }
    if order.status == "cancelled":
        raise BizError(error_codes.STATE_CONFLICT, "订单已取消，支付回调无效（如已扣款请联系客服）")

    quote = db.get(Quote, order.quote_id)
    if quote is None:
        raise BizError(error_codes.INTERNAL_ERROR, "订单关联报价单丢失")

    db.add(
        Payment(
            order_id=order.id,
            status=normalized,
            channel=req.channel or "mock",
            callback_json=b.dump(req.model_dump(mode="json")),
            paid_at=timeutil.now() if normalized == "paid" else None,
        )
    )

    if normalized != "paid":
        order.status = "failed" if normalized == "failed" else "cancelled"
        db.flush()
        audit.emit(
            "payment_callback",
            actor="trade",
            session_id=order.session_id,
            request_id=request_id or req.request_id,
            db=db,
            summary=f"支付回调 {order.id} 结果 {normalized}",
            detail={"order_id": order.id, "status": normalized, "amount": fmt_cents(order.amount_cents)},
        )
        return {
            "order_id": order.id,
            "status": order.status,
            "amount": fmt_cents(order.amount_cents),
            "policy_no": None,
            "pdf_url": None,
        }

    order.status = "paid"
    order.paid_at = timeutil.now()
    db.flush()

    pol = policy_svc.generate(db, order, quote, paid_at=order.paid_at, base_request=base_request)
    pdf_url = policy_svc.public(pol, base_request)["pdf_url"]

    # 收口：同一台车上没被支付的暂存报价（含 plan / plan_items / underwriting）全部删除
    purged = lifecycle.purge_siblings(db, quote=quote, request_id=request_id or req.request_id)

    audit.emit(
        "payment_callback",
        actor="trade",
        session_id=order.session_id,
        request_id=request_id or req.request_id,
        db=db,
        summary=f"支付回调成功 {order.id} {fmt_cents(order.amount_cents)} 元，验签通过",
        detail={
            "order_id": order.id,
            "amount": fmt_cents(order.amount_cents),
            "channel": req.channel,
            "verify": "mock-token-ok",
        },
    )
    audit.emit(
        "payment_confirmed",
        actor="trade",
        session_id=order.session_id,
        db=db,
        summary=f"订单 {order.id} 支付确认，开始出单",
        detail={"order_id": order.id, "policy_no": pol.policy_no},
    )
    audit.emit(
        "policy_issued",
        actor="trade",
        session_id=order.session_id,
        db=db,
        summary=f"出单成功 {pol.policy_no} {order.plate}",
        detail={
            "policy_no": pol.policy_no,
            "pdf_path": pol.pdf_path,
            "pdf_url": pdf_url,
            "drafts_purged": purged,
            "period": {"start_at": timeutil.iso(pol.start_at), "end_at": timeutil.iso(pol.end_at)},
        },
    )

    return {
        "order_id": order.id,
        "status": "paid",
        "amount": fmt_cents(order.amount_cents),
        "policy_no": pol.policy_no,
        "pdf_url": pdf_url,
        "policy": policy_svc.public(pol, base_request),
        "drafts_purged": purged.get("quotes", 0),
    }


def status(db: Session, order_id: str, base_request=None) -> dict:  # noqa: ANN001
    order = db.get(Order, order_id)
    if order is None:
        raise BizError(error_codes.NOT_FOUND, f"订单不存在：{order_id}")
    quote = db.get(Quote, order.quote_id)
    pol = db.scalars(select(Policy).where(Policy.order_id == order.id)).first()
    return {
        "order_id": order.id,
        "quote_id": order.quote_id,
        "status": order.status,
        "amount": fmt_cents(order.amount_cents),
        "plate": order.plate,
        "payment_url": order.payment_url,
        "created_at": timeutil.iso(order.created_at),
        "paid_at": timeutil.iso(order.paid_at),
        "policy_no": pol.policy_no if pol else None,
        "pdf_url": policy_svc.public(pol, base_request)["pdf_url"] if pol else None,
        "quote_expired": b.is_expired(quote.valid_until) if quote else True,
    }


def cancel(db: Session, order_id: str, *, request_id: Optional[str] = None) -> dict:
    order = db.get(Order, order_id)
    if order is None:
        raise BizError(error_codes.NOT_FOUND, f"订单不存在：{order_id}")
    if order.status == "paid":
        raise BizError(error_codes.STATE_CONFLICT, "订单已支付，不能取消（如需退款请走人工）")
    if order.status == "cancelled":
        return {"order_id": order.id, "status": "cancelled", "cached": True}
    order.status = "cancelled"
    order.cancelled_at = timeutil.now()
    quote = db.get(Quote, order.quote_id)
    if quote and quote.status == lifecycle.ORDERED:
        quote.status = lifecycle.DRAFT  # 释放锁价，回到暂存，重新下单前仍可被复用
    db.flush()
    audit.emit(
        "order_created",
        actor="trade",
        session_id=order.session_id,
        request_id=request_id,
        db=db,
        summary=f"取消订单 {order.id}（释放锁价）",
        # 契约 13.1 的事件枚举是冻结的、没有 order_cancelled，
        # 所以 event_type 仍归到 order_created，用 action 字段区分语义，
        # 监控后台按 detail.action 过滤即可，不会把取消误读成新建。
        detail={"order_id": order.id, "status": "cancelled", "action": "cancel"},
    )
    return {"order_id": order.id, "status": "cancelled", "cached": False}


def _public(order: Order, quote: Optional[Quote], base_request=None, cached: bool = False) -> dict:  # noqa: ANN001
    return {
        "order_id": order.id,
        "quote_id": order.quote_id,
        "underwriting_id": order.underwriting_id,
        "plate": order.plate,
        "amount": fmt_cents(order.amount_cents),
        "status": order.status,
        "payment_url": order.payment_url or pay_url(order.id, base_request),
        "pay_token": order.pay_token,
        "created_at": timeutil.iso(order.created_at),
        "cached": cached,
    }
