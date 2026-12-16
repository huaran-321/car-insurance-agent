"""统一错误码（契约 9.1）。响应体一律 {code, msg, data}。"""
from fastapi import Request
from fastapi.responses import JSONResponse

ERR_MSG = {
    0: "ok",
    40001: "参数校验失败",
    40101: "未登录或 token 已过期",
    40301: "无权限",
    40401: "资源不存在",
    40901: "状态冲突，请刷新会话状态",
    42201: "业务规则校验未通过",
    42901: "操作过于频繁，请稍后再试",
    50001: "服务器内部错误",
    50201: "上游服务调用失败",
    50301: "服务暂不可用",
}
HTTP_STATUS = {
    40001: 400, 40101: 401, 40301: 403, 40401: 404, 40901: 409,
    42201: 422, 42901: 429, 50001: 500, 50201: 502, 50301: 503,
}


class ApiError(Exception):
    def __init__(self, code: int, msg: str | None = None, data=None):
        self.code = code
        self.msg = msg or ERR_MSG.get(code, "error")
        self.data = data
        super().__init__(self.msg)

    @property
    def message(self) -> str:   # B 的 BizError 用 .msg，C 旧代码两处用 .message，统一别名
        return self.msg


def ok(data=None, msg: str = "ok"):
    return {"code": 0, "msg": msg, "data": data}


async def api_error_handler(request: Request, exc: ApiError):
    return JSONResponse(
        status_code=HTTP_STATUS.get(exc.code, 400),
        content={"code": exc.code, "msg": exc.msg, "data": exc.data},
    )


async def unhandled_error_handler(request: Request, exc: Exception):
    import logging
    logging.getLogger("app").exception("unhandled error: %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"code": 50001, "msg": ERR_MSG[50001], "data": None})
