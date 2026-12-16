"""进程内服务门面（**给 C 用的推荐接入方式**）。

为什么要有它？
    C 和 B 在同一个 FastAPI 进程里，C 处理一次"用户说：给冀A88888续保"要串：
    报价 -> 核保 -> 建单 -> 支付回调，如果把每一步都写成对本机 8000 端口的 HTTP 请求，
    会有三个问题：① 自调用占连接、超时配置翻倍；② 请求体在 JSON 间来回序列化丢精度；
    ③ 事务断开，出问题只能靠补偿。用这个门面，C 直接 `trade_api.quote(...)` 拿 dict，
    事务、审计、ID 全部和 REST 走同一套 service 代码，行为完全一致。

约定：
    - 入参可以是 dict，也可以是 schemas 里的 Pydantic 对象；
    - 返回**裸 data**（已解信封），失败抛 shared.envelope.BizError（C 的全局异常处理已接管）；
    - 每次调用内部开一个 session_scope（一次提交），要跨动作事务请用 `session_scope()` + services。

示例：
    from app.trade.service_api import trade_api

    quote = trade_api.quote({...})                 # 拿 data
    uw    = trade_api.submit_underwriting({"quote_id": quote["quote_id"]})
    order = trade_api.create_order({"quote_id": quote["quote_id"], "underwriting_id": uw["underwriting_id"]})
    paid  = trade_api.payment_callback({"order_id": order["order_id"], "status": "success",
                                        "token": order["pay_token"]})
"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel

from ..shared import audit, db as db_mod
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
from .services import order as order_svc
from .services import policy as policy_svc
from .services import quote as quote_svc
from .services import underwriting as uw_svc
from .services.base import list_insurers


def _model(cls, payload: Any):  # noqa: ANN001
    if isinstance(payload, cls):
        return payload
    if isinstance(payload, BaseModel):
        return cls.model_validate(payload.model_dump())
    return cls.model_validate(payload or {})


class TradeAPI:
    """交易域进程内门面。无状态，可全局单例。"""

    # ---------------- 基础数据 ----------------
    def insurers(self, keyword: Optional[str] = None) -> list[dict]:
        with db_mod.session_scope() as db:
            return list_insurers(db, keyword)

    def history(self, plate: Optional[str] = None, vin: Optional[str] = None) -> dict:
        with db_mod.session_scope() as db:
            return history_svc.query(db, plate, vin)

    # ---------------- 报价 ----------------
    def quote(self, payload: Any, request_id: Optional[str] = None) -> dict:
        req = _model(QuoteRequest, payload)
        with db_mod.session_scope() as db:
            return quote_svc.calculate(db, req, request_id=request_id or req.request_id)

    def compare(self, payload: Any, request_id: Optional[str] = None) -> dict:
        req = _model(CompareRequest, payload)
        with db_mod.session_scope() as db:
            return quote_svc.compare(db, req, request_id=request_id or req.request_id)

    def get_quote(self, quote_id: str) -> dict:
        with db_mod.session_scope() as db:
            return quote_svc.get(db, quote_id)

    def refresh_quote(self, quote_id: str, request_id: Optional[str] = None) -> dict:
        with db_mod.session_scope() as db:
            return quote_svc.refresh(db, quote_id, request_id=request_id)

    # ---------------- 核保 ----------------
    def submit_underwriting(self, payload: Any, request_id: Optional[str] = None) -> dict:
        req = _model(UnderwritingRequest, payload)
        with db_mod.session_scope() as db:
            return uw_svc.submit(db, req, request_id=request_id or req.request_id)

    def add_materials(self, underwriting_id: str, files: list, note: Optional[str] = None) -> dict:
        req = MaterialsRequest(files=[f if isinstance(f, (str, dict)) else str(f) for f in files], note=note)
        with db_mod.session_scope() as db:
            return uw_svc.add_materials(db, underwriting_id, req)

    def get_underwriting(self, underwriting_id: str) -> dict:
        with db_mod.session_scope() as db:
            return uw_svc.get(db, underwriting_id)

    # ---------------- 订单 / 支付 / 保单 ----------------
    def create_order(self, payload: Any, request_id: Optional[str] = None, base_request=None) -> dict:  # noqa: ANN001
        req = _model(OrderRequest, payload)
        with db_mod.session_scope() as db:
            return order_svc.create(db, req, request_id=request_id or req.request_id, base_request=base_request)

    def pay(self, order_id: str, base_request=None) -> dict:  # noqa: ANN001
        with db_mod.session_scope() as db:
            return order_svc.pay(db, order_id, base_request=base_request)

    def payment_callback(self, payload: Any, base_request=None) -> dict:  # noqa: ANN001
        req = _model(PaymentCallbackRequest, payload)
        with db_mod.session_scope() as db:
            return order_svc.callback(db, req, request_id=req.request_id, base_request=base_request)

    def order_status(self, order_id: str, base_request=None) -> dict:  # noqa: ANN001
        with db_mod.session_scope() as db:
            return order_svc.status(db, order_id, base_request=base_request)

    def cancel_order(self, order_id: str) -> dict:
        with db_mod.session_scope() as db:
            return order_svc.cancel(db, order_id)

    def policy(self, order_id: str, base_request=None) -> dict:  # noqa: ANN001
        with db_mod.session_scope() as db:
            return policy_svc.get_by_order(db, order_id, request=base_request)

    def policies(self, user_id: Optional[str] = None, plate: Optional[str] = None, base_request=None) -> dict:  # noqa: ANN001
        with db_mod.session_scope() as db:
            return policy_svc.list_policies(db, user_id=user_id, plate=plate, request=base_request)

    # ---------------- 批量 ----------------
    def batch_quote(self, batch_id: str, items: list[dict], request_id: Optional[str] = None) -> dict:
        req = BatchQuoteRequest(items=items)
        with db_mod.session_scope() as db:
            return batch_svc.quote_batch(db, batch_id, req, request_id=request_id)

    # ---------------- 审计（C 的 /admin 接口与 /ws/admin 复用） ----------------
    def timeline(self, session_id: str, event_type: Optional[str] = None, since_id: int = 0, limit: int = 200) -> dict:
        with db_mod.session_scope() as db:
            return audit.query_timeline(db, session_id, event_type=event_type, since_id=since_id, limit=limit)

    def subscribe_audit(self):
        """C 的 /ws/admin 连上后：`q = trade_api.subscribe_audit()`，循环 await q.get()。"""
        return audit.audit_hub.subscribe()

    def unsubscribe_audit(self, queue) -> None:  # noqa: ANN001
        audit.audit_hub.unsubscribe(queue)


trade_api = TradeAPI()
