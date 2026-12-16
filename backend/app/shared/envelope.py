"""统一响应信封 {code,msg,data}（契约 5.1）。

接入方式（重要，避免和 C 的框架打架）：
- 每个 APIRouter 声明 `route_class=EnvelopeRoute`：被它处理的路由，返回裸 dict/list 会自动包成信封；
  已经返回 Response（文件下载、SSE）或已含 code/msg/data 的结果会原样透传 —— 幂等，不会双层包裹。
- 异常统一走 `install_exception_handlers(app)`：BizError / 参数校验 / HTTPException / 兜底异常。
- C 的主应用若也启用 EnvelopeRoute，两层同时存在也安全（幂等）。

业务代码里抛错只抛 BizError：
    raise BizError(error_codes.BIZ_VALIDATION_FAILED, "起保日必须晚于今天")
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import error_codes

logger = logging.getLogger("app.shared.envelope")


class BizError(Exception):
    """业务异常：必须是可判定的、能告诉用户的错误。"""

    def __init__(self, code: int, msg: str = "", data: Any = None, http_status: Optional[int] = None):
        self.code = int(code)
        self.msg = msg or error_codes.message_of(self.code)
        self.data = data
        self.http_status = http_status or error_codes.http_status_of(self.code)
        super().__init__(self.msg)


def ok(data: Any = None, msg: str = "ok") -> Dict[str, Any]:
    """直接构造成功信封（service 层给你 C 在进程内调用时返回这个结构）。"""
    return {"code": error_codes.OK, "msg": msg, "data": data}


def fail(code: int, msg: str = "", data: Any = None) -> Dict[str, Any]:
    return {"code": int(code), "msg": msg or error_codes.message_of(code), "data": data}


def _is_enveloped(payload: Any) -> bool:
    return isinstance(payload, dict) and {"code", "msg", "data"} <= set(payload.keys())


class EnvelopeRoute(APIRoute):
    """把端点返回的裸数据自动包成 {code:0,msg:"ok",data:...}。"""

    def get_route_handler(self):  # noqa: ANN201
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            response = await original(request)
            return _wrap(response)

        return handler


def _wrap(response: Response) -> Response:
    # 非 JSON（文件流 / 204 / PDF）原样返回
    if response.status_code == 204:
        return response
    ctype = response.headers.get("content-type", "")
    if "application/json" not in ctype:
        return response
    body = getattr(response, "body", None)
    if not body:
        return response
    try:
        payload = json.loads(body)
    except (ValueError, TypeError):
        return response
    if _is_enveloped(payload):
        return response
    headers = {
        k: v
        for k, v in response.headers.items()
        if k.lower() not in {"content-length", "content-type"}
    }
    return JSONResponse(
        content={"code": error_codes.OK, "msg": "ok", "data": payload},
        status_code=response.status_code,
        headers=headers,
    )


def _error_response(code: int, msg: str, data: Any = None, http_status: Optional[int] = None) -> JSONResponse:
    return JSONResponse(
        status_code=http_status or error_codes.http_status_of(code),
        content={"code": int(code), "msg": msg or error_codes.message_of(code), "data": data},
    )


def install_exception_handlers(app: FastAPI) -> None:
    """注册全局异常处理。C 的主应用调一次即可；B 独立启动也会调一次。"""

    @app.exception_handler(BizError)
    async def _biz_error(_: Request, exc: BizError) -> JSONResponse:
        return _error_response(exc.code, exc.msg, exc.data, exc.http_status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        detail = []
        for err in exc.errors():
            loc = ".".join(str(p) for p in err.get("loc", []) if p != "body")
            detail.append(f"{loc}: {err.get('msg', '')}")
        return _error_response(
            error_codes.PARAM_ERROR,
            "参数错误：" + "；".join(detail[:5]),
            {"errors": detail},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {
            401: error_codes.UNAUTHORIZED,
            403: error_codes.FORBIDDEN,
            404: error_codes.NOT_FOUND,
            409: error_codes.STATE_CONFLICT,
            429: error_codes.RATE_LIMITED,
        }.get(exc.status_code, error_codes.INTERNAL_ERROR if exc.status_code >= 500 else error_codes.PARAM_ERROR)
        return _error_response(code, str(exc.detail), http_status=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error: %s", exc)
        return _error_response(error_codes.INTERNAL_ERROR, "服务内部错误，请稍后重试")

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError) -> JSONResponse:
        return _error_response(error_codes.PARAM_ERROR, str(exc) or "参数错误")


def use_envelope_route(app: FastAPI) -> None:
    """把整个应用的默认 route_class 换成 EnvelopeRoute。

    必须在 include_router 之前调用，否则已注册路由不生效。
    """
    app.router.route_class = EnvelopeRoute
