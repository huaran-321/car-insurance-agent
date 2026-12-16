"""两进程模式下的 HTTP 客户端（C 不想跟 B 同进程时用）。

什么时候用谁？
    同一进程（推荐）  from app.trade import install, trade_api   —— 零网络、事务连贯
    两个进程（备选）  from app.trade import TradeClient          —— B 单独跑在 8000

这个客户端只做三件容易做错的事：
1. **解信封**：REST 返回 {"code":0,"msg":"ok","data":{...}}，这里直接给你 data；
2. **错误映射**：code != 0 一律抛 BizError(同样的 code/msg)，让 C 的处理逻辑与进程内模式一致；
3. **超时**：契约 9.4 规定 C→B 超时 5s、失败不重试（B 是本机服务，失败即 bug）。

用法：
    from app.trade import TradeClient

    b = TradeClient()                       # 默认 http://127.0.0.1:8000
    b = TradeClient("http://192.168.1.50:8000", timeout=5)

    q  = b.quote({...})
    uw = b.submit_underwriting({"quote_id": q["quote_id"]})
    o  = b.create_order({"quote_id": q["quote_id"], "underwriting_id": uw["underwriting_id"]})
    b.payment_callback({"order_id": o["order_id"], "status": "success", "token": o["pay_token"]})
"""

from __future__ import annotations

import os
from typing import Any, Optional

import httpx

from ..shared import error_codes
from ..shared.envelope import BizError

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT = 5.0  # 契约 9.4：C→B 5s，失败不重试


class TradeClient:
    """交易域 HTTP 客户端。线程安全（每次都新建连接池里的连接）。"""

    def __init__(
        self,
        base_url: Optional[str] = None,
        timeout: float = DEFAULT_TIMEOUT,
        *,
        transport: Optional[httpx.BaseTransport] = None,
        headers: Optional[dict] = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("TRADE_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._client = httpx.Client(
            base_url=self.base_url,
            timeout=timeout,
            transport=transport,
            headers={"Content-Type": "application/json", **(headers or {})},
        )

    # ------------------------------------------------------------------ #
    # 底层
    # ------------------------------------------------------------------ #
    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Optional[dict] = None,
    ) -> Any:
        try:
            resp = self._client.request(method, path, json=json, params=params)
        except httpx.TimeoutException as exc:
            raise BizError(
                error_codes.UPSTREAM_FAILED,
                f"交易服务超时（{self.timeout}s）：{method} {path}",
            ) from exc
        except httpx.HTTPError as exc:
            raise BizError(
                error_codes.UPSTREAM_FAILED,
                f"交易服务不可达：{self.base_url}{path}（{exc.__class__.__name__}）",
            ) from exc

        try:
            payload = resp.json()
        except ValueError:
            payload = None

        # 非 JSON（PDF 流）直接交给调用方
        if not isinstance(payload, dict) or "code" not in payload:
            if resp.status_code >= 400:
                raise BizError(
                    error_codes.PARAM_ERROR if resp.status_code < 500 else error_codes.INTERNAL_ERROR,
                    f"交易服务返回 HTTP {resp.status_code}",
                )
            return resp.content

        code = int(payload.get("code") or 0)
        if code != error_codes.OK:
            raise BizError(code, payload.get("msg") or "", payload.get("data"))
        return payload.get("data")

    def get(self, path: str, **params: Any) -> Any:
        return self._request("GET", path, params={k: v for k, v in params.items() if v is not None})

    def post(self, path: str, body: Any = None) -> Any:
        return self._request("POST", path, json=body or {})

    # ------------------------------------------------------------------ #
    # 与 service_api.TradeAPI 同名的方法（两套模式可无痛切换）
    # ------------------------------------------------------------------ #
    def health(self) -> dict:
        return self.get("/healthz")

    def insurers(self, keyword: Optional[str] = None) -> list[dict]:
        data = self.get("/api/insurers", keyword=keyword)
        return data.get("items") if isinstance(data, dict) else data

    def history(self, plate: Optional[str] = None, vin: Optional[str] = None) -> dict:
        return self.get("/api/vehicles/history", plate=plate, vin=vin)

    def quote(self, payload: Any, request_id: Optional[str] = None) -> dict:
        body = _with(payload, request_id)
        return self.post("/api/quote/calculate", body)

    def compare(self, payload: Any, request_id: Optional[str] = None) -> dict:
        body = _with(payload, request_id)
        return self.post("/api/quote/compare", body)

    def get_quote(self, quote_id: str) -> dict:
        return self.get(f"/api/quotes/{quote_id}")

    def refresh_quote(self, quote_id: str, request_id: Optional[str] = None) -> dict:
        return self.post(f"/api/quotes/{quote_id}/refresh", {"request_id": request_id})

    def submit_underwriting(self, payload: Any, request_id: Optional[str] = None) -> dict:
        body = _with(payload, request_id)
        return self.post("/api/underwriting/submit", body)

    def add_materials(self, underwriting_id: str, files: list, note: Optional[str] = None) -> dict:
        return self.post(
            f"/api/underwriting/{underwriting_id}/materials", {"files": files, "note": note}
        )

    def get_underwriting(self, underwriting_id: str) -> dict:
        return self.get(f"/api/underwriting/{underwriting_id}")

    def create_order(self, payload: Any, request_id: Optional[str] = None) -> dict:
        body = _with(payload, request_id)
        return self.post("/api/orders", body)

    def pay(self, order_id: str) -> dict:
        return self.post(f"/api/orders/{order_id}/pay", {"channel": "mock"})

    def payment_callback(self, payload: Any) -> dict:
        return self.post("/api/payment/callback", payload)

    def order_status(self, order_id: str) -> dict:
        return self.get(f"/api/orders/{order_id}/status")

    def cancel_order(self, order_id: str) -> dict:
        return self.post(f"/api/orders/{order_id}/cancel", {})

    def policy(self, order_id: str) -> dict:
        return self.get(f"/api/policies/{order_id}")

    def policies(self, user_id: Optional[str] = None, plate: Optional[str] = None) -> dict:
        return self.get("/api/policies", user_id=user_id, plate=plate)

    def policy_pdf(self, order_id: str) -> bytes:
        return self._request("GET", f"/api/policies/{order_id}/pdf")

    def batch_quote(self, batch_id: str, items: list[dict], request_id: Optional[str] = None) -> dict:
        return self.post(f"/api/batch/{batch_id}/quote", {"items": items, "request_id": request_id})

    # ------------------------------------------------------------------ #
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "TradeClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def _with(payload: Any, request_id: Optional[str]) -> dict:
    body = dict(payload or {}) if isinstance(payload, dict) else getattr(payload, "__dict__", {})
    if request_id and "request_id" not in body:
        body["request_id"] = request_id
    return body


def get_client(base_url: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT) -> TradeClient:
    """按环境变量 TRADE_BASE_URL 造一个客户端（C 的配置文件里只需一个地址）。"""
    return TradeClient(base_url, timeout)
