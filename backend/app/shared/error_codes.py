"""统一错误码表（契约 9.1）。

REST 的 `code` 字段与 WS `error` 事件共用同一套码值，前端只写一份映射。
"""

from __future__ import annotations

from typing import Final

OK: Final = 0
PARAM_ERROR: Final = 40001
UNAUTHORIZED: Final = 40101
FORBIDDEN: Final = 40301
NOT_FOUND: Final = 40401
STATE_CONFLICT: Final = 40901
BIZ_VALIDATION_FAILED: Final = 42201
RATE_LIMITED: Final = 42901
INTERNAL_ERROR: Final = 50001
UPSTREAM_FAILED: Final = 50201
MAINTENANCE: Final = 50301

#: code -> HTTP 状态码（异常处理器按它回 HTTP 层）
HTTP_STATUS: dict[int, int] = {
    OK: 200,
    PARAM_ERROR: 400,
    UNAUTHORIZED: 401,
    FORBIDDEN: 403,
    NOT_FOUND: 404,
    STATE_CONFLICT: 409,
    BIZ_VALIDATION_FAILED: 422,
    RATE_LIMITED: 429,
    INTERNAL_ERROR: 500,
    UPSTREAM_FAILED: 502,
    MAINTENANCE: 503,
}

MESSAGES: dict[int, str] = {
    OK: "ok",
    PARAM_ERROR: "参数错误",
    UNAUTHORIZED: "未登录或登录已过期",
    FORBIDDEN: "无权访问",
    NOT_FOUND: "资源不存在",
    STATE_CONFLICT: "当前状态不允许该操作",
    BIZ_VALIDATION_FAILED: "业务校验失败",
    RATE_LIMITED: "请求过于频繁",
    INTERNAL_ERROR: "服务内部错误",
    UPSTREAM_FAILED: "上游依赖失败",
    MAINTENANCE: "服务维护中",
}


def http_status_of(code: int) -> int:
    return HTTP_STATUS.get(int(code), 400)


def message_of(code: int) -> str:
    return MESSAGES.get(int(code), "未知错误")
