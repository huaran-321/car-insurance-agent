"""交易域 REST 路由（契约 5.1 的 10~22 / 30 / 34 / 36 / 37 号接口）。

这一层必须"薄"：只做 参数解析 -> 调 service -> 返回 data。
所有信封（{code,msg,data}）由 EnvelopeRoute 自动包，业务代码返回裸 dict。

挂载方式（C 的主应用）：
    from app.trade.router import trade_router
    app.include_router(trade_router)          # 已经带 /api 前缀，不要再加
"""

from __future__ import annotations

import os
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.orm import Session

from ..shared import coverage_codes, db as db_mod, error_codes
from ..shared.envelope import BizError, EnvelopeRoute
from ..shared.timeutil import now_iso
from .schemas import (
    BatchQuoteRequest,
    CompareRequest,
    MaterialsRequest,
    OrderRequest,
    PaymentCallbackRequest,
    QuoteRequest,
    UnderwritingRequest,
)
from .services import batch as batch_svc
from .services import history as history_svc
from .services import lifecycle as lifecycle_svc
from .services import order as order_svc
from .services import policy as policy_svc
from .services import quote as quote_svc
from .services import underwriting as uw_svc
from .services.base import list_insurers

trade_router = APIRouter(prefix="/api", tags=["trade"], route_class=EnvelopeRoute)


def _trade_http_auth(request: Request, authorization: str = Header(default="")) -> None:
    """TRADE_HTTP_AUTH=1 时所有交易 HTTP 路由要求有效登录 JWT。

    C 侧编排走 trade_api 进程内调用，不经过 HTTP，不受影响；
    tests_b 以 TRADE_HTTP_AUTH=0（默认）运行。
    """
    if os.getenv("TRADE_HTTP_AUTH", "0").strip() != "1":
        return
    token = authorization[7:].strip() if authorization[:7].lower() == "bearer " else ""
    if not token:
        token = request.query_params.get("token", "")   # PDF 等浏览器直链带不了头，用 ?token= 回退
    if not token:
        raise HTTPException(status_code=401, detail="trade: missing bearer token")
    try:
        import jwt as _jwt

        from ..shared.config import settings as _st
        _jwt.decode(token, _st.JWT_SECRET, algorithms=["HS256"])
    except Exception:
        raise HTTPException(status_code=401, detail="trade: invalid token")


trade_router.dependencies.append(Depends(_trade_http_auth))


def _req_id(x_request_id: Optional[str], body_id: Optional[str] = None) -> Optional[str]:
    return x_request_id or body_id


def internal_guard(
    x_internal_token: Optional[str] = Header(None, alias="X-Internal-Token"),
) -> None:
    """可选内部鉴权：设置 TRADE_INTERNAL_TOKEN 后，C 调 B 必须带同一 token。

    不设置则完全放行（开发期方便 curl 自测）。A 直连的接口不加这个依赖。
    """
    expected = os.getenv("TRADE_INTERNAL_TOKEN", "").strip()
    if not expected:
        return
    if (x_internal_token or "").strip() != expected:
        raise BizError(error_codes.UNAUTHORIZED, "内部调用令牌缺失或错误（X-Internal-Token）")


# --------------------------------------------------------------------------- #
# B1 保司 / 基础数据
# --------------------------------------------------------------------------- #
@trade_router.get("/insurers", summary="保司列表（11）")
def get_insurers(
    keyword: Optional[str] = Query(None, description="按名称/简称/口语别名过滤"),
    db: Session = Depends(db_mod.get_db_session),
):
    items = list_insurers(db, keyword)
    return {"items": items, "count": len(items)}


@trade_router.get("/trade/coverages", summary="险种代码字典（B 侧扩展，给 A/LLM 用）")
def get_coverages():
    return {
        "items": coverage_codes.to_public_list(),
        "order": list(coverage_codes.ORDER),
        "commercial_main": list(coverage_codes.COMMERCIAL_MAIN),
    }


@trade_router.get("/trade/health", summary="交易域健康检查（B 侧扩展）")
def trade_health(db: Session = Depends(db_mod.get_db_session)):
    from .models import Insurer, Quote

    return {
        "status": "ok",
        "version": "0.3.0",
        "insurers": db.query(Insurer).count(),
        "quotes": db.query(Quote).count(),
        "ts": now_iso(),
    }


# --------------------------------------------------------------------------- #
# B5 老用户历史
# --------------------------------------------------------------------------- #
@trade_router.get("/vehicles/history", summary="上年保单（10）")
def vehicle_history(
    plate: Optional[str] = Query(None),
    vin: Optional[str] = Query(None),
    db: Session = Depends(db_mod.get_db_session),
):
    return history_svc.query(db, plate, vin)


# --------------------------------------------------------------------------- #
# B2 报价
# --------------------------------------------------------------------------- #
@trade_router.post("/quote/calculate", summary="单保司报价（12）", dependencies=[Depends(internal_guard)])
def post_quote_calculate(
    req: QuoteRequest,
    request: Request,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return quote_svc.calculate(db, req, request_id=_req_id(x_request_id, req.request_id))


@trade_router.post("/quote/compare", summary="多保司比价（13）", dependencies=[Depends(internal_guard)])
def post_quote_compare(
    req: CompareRequest,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return quote_svc.compare(db, req, request_id=_req_id(x_request_id, req.request_id))


@trade_router.get("/quotes/{quote_id}", summary="报价单详情（14）")
def get_quote(quote_id: str, db: Session = Depends(db_mod.get_db_session)):
    return quote_svc.get(db, quote_id)


@trade_router.post("/quotes/{quote_id}/refresh", summary="报价过期后重报（34）")
def post_quote_refresh(
    quote_id: str,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return quote_svc.refresh(db, quote_id, request_id=x_request_id)


# --------------------------------------------------------------------------- #
# B3 核保
# --------------------------------------------------------------------------- #
@trade_router.post("/underwriting/submit", summary="提交核保（15）", dependencies=[Depends(internal_guard)])
def post_underwriting_submit(
    req: UnderwritingRequest,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return uw_svc.submit(db, req, request_id=_req_id(x_request_id, req.request_id))


@trade_router.post(
    "/underwriting/{underwriting_id}/materials",
    summary="补验车材料后重新核保（16）",
    dependencies=[Depends(internal_guard)],
)
def post_underwriting_materials(
    underwriting_id: str,
    req: MaterialsRequest,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return uw_svc.add_materials(db, underwriting_id, req, request_id=_req_id(x_request_id, req.request_id))


@trade_router.get("/underwriting/{underwriting_id}", summary="核保结果查询（B 侧扩展）")
def get_underwriting(underwriting_id: str, db: Session = Depends(db_mod.get_db_session)):
    return uw_svc.get(db, underwriting_id)


# --------------------------------------------------------------------------- #
# B4 订单 / 支付 / 保单
# --------------------------------------------------------------------------- #
@trade_router.post("/orders", summary="创建订单（17）", dependencies=[Depends(internal_guard)])
def post_order(
    req: OrderRequest,
    request: Request,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return order_svc.create(db, req, request_id=_req_id(x_request_id, req.request_id), base_request=request)


@trade_router.post("/orders/{order_id}/pay", summary="发起支付（18）")
def post_order_pay(
    order_id: str,
    request: Request,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return order_svc.pay(db, order_id, request_id=x_request_id, base_request=request)


@trade_router.get("/orders/{order_id}/status", summary="订单状态（19）")
def get_order_status(order_id: str, request: Request, db: Session = Depends(db_mod.get_db_session)):
    return order_svc.status(db, order_id, base_request=request)


@trade_router.post("/orders/{order_id}/cancel", summary="取消未支付订单（37）")
def post_order_cancel(
    order_id: str,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return order_svc.cancel(db, order_id, request_id=x_request_id)


@trade_router.post("/payment/callback", summary="模拟支付回调（20，幂等）")
def post_payment_callback(
    req: PaymentCallbackRequest,
    request: Request,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return order_svc.callback(db, req, request_id=_req_id(x_request_id, req.request_id), base_request=request)


@trade_router.get("/policies", summary="保单列表（36）")
def get_policies(
    request: Request,
    user_id: Optional[str] = Query(None),
    plate: Optional[str] = Query(None),
    db: Session = Depends(db_mod.get_db_session),
):
    return policy_svc.list_policies(db, user_id=user_id, plate=plate, request=request)


@trade_router.get("/policies/{order_id}", summary="保单明细（21）")
def get_policy(order_id: str, request: Request, db: Session = Depends(db_mod.get_db_session)):
    return policy_svc.get_by_order(db, order_id, request=request)


@trade_router.get("/policies/{order_id}/pdf", summary="保单 PDF（22）", response_class=Response)
def get_policy_pdf(order_id: str, db: Session = Depends(db_mod.get_db_session)):
    content, filename = policy_svc.render_pdf_bytes(db, order_id)
    is_pdf = filename.lower().endswith(".pdf")
    media = "application/pdf" if is_pdf else "text/html; charset=utf-8"
    return Response(
        content=content,
        media_type=media,
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "X-PDF-Fallback": "0" if is_pdf else "1",
        },
    )


# --------------------------------------------------------------------------- #
# B5 批量
# --------------------------------------------------------------------------- #
@trade_router.post("/batch/{batch_id}/quote", summary="批量报价（30）", dependencies=[Depends(internal_guard)])
def post_batch_quote(
    batch_id: str,
    req: BatchQuoteRequest,
    x_request_id: Optional[str] = Header(None, alias="X-Request-Id"),
    db: Session = Depends(db_mod.get_db_session),
):
    return batch_svc.quote_batch(db, batch_id, req, request_id=_req_id(x_request_id, req.request_id))


# --------------------------------------------------------------------------- #
# 暂存报价生命周期（演示 / 运维用）
# --------------------------------------------------------------------------- #
@trade_router.get("/trade/quotes/stats", summary="报价单状态统计（暂存/已下单/已过期）")
def get_quote_stats(db: Session = Depends(db_mod.get_db_session)):
    return lifecycle_svc.stats(db)


@trade_router.post("/trade/drafts/purge", summary="清理暂存报价（默认清 24h 前未支付的）")
def purge_drafts(
    hours: Optional[int] = Query(None, ge=0, le=720, description="保留小时数，缺省取 TRADE_DRAFT_TTL_HOURS"),
    db: Session = Depends(db_mod.get_db_session),
):
    return lifecycle_svc.purge_stale(db, hours=hours, emit_audit=True)
