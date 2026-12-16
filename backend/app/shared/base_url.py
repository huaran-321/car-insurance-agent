"""对外 URL 拼接（契约 12.1）：代码里禁止出现 localhost / 127.0.0.1 硬编码。

优先级：
1. 环境变量 PUBLIC_BASE_URL（如 http://192.168.1.50:8000）—— 联调/答辩唯一正解；
2. 传入的 Request（str(request.base_url)）—— 本机开发兜底，自动跟随实际访问地址；
3. 都没有 → 返回相对路径（前端用自身 baseURL 解析）。

支付页由 A 渲染（路由 /pay/:orderId），保单 PDF 由 B 托管。所以有两个 base：
    PUBLIC_BASE_URL    后端自身地址（pdf_url 用）
    FRONTEND_BASE_URL  前端地址（payment_url 用），未配置时回落到 PUBLIC_BASE_URL
"""

from __future__ import annotations

import logging
import os
from typing import Optional

logger = logging.getLogger("app.shared.base_url")

_warned = False


def _clean(url: str) -> str:
    return (url or "").strip().rstrip("/")


def public_base_url() -> str:
    return _clean(os.getenv("PUBLIC_BASE_URL", ""))


def frontend_base_url() -> str:
    return _clean(os.getenv("FRONTEND_BASE_URL", "")) or public_base_url()


def abs_url(path: str, request=None) -> str:  # noqa: ANN001
    """把 /api/policies/x/pdf 这类路径拼成绝对 URL。"""
    global _warned
    if not path:
        return path
    if path.startswith(("http://", "https://", "ws://", "wss://")):
        return path
    p = path if path.startswith("/") else "/" + path
    base = public_base_url()
    if not base and request is not None:
        try:
            base = _clean(str(request.base_url))
        except Exception:  # pragma: no cover
            base = ""
    if not base and not _warned:
        logger.warning("PUBLIC_BASE_URL 未配置，返回相对 URL（同伴机器上可能打不开，见契约 12.1）")
        _warned = True
    return f"{base}{p}" if base else p


def pay_url(order_id: str, request=None) -> str:  # noqa: ANN001
    """模拟支付页由 A 渲染：{FRONTEND_BASE_URL}/pay/{order_id}。"""
    base = _clean(os.getenv("FRONTEND_BASE_URL", "")) or public_base_url()
    if not base and request is not None:
        base = _clean(str(request.base_url))
    path = f"/pay/{order_id}"
    return f"{base}{path}" if base else path


def pdf_url(order_id: str, request=None) -> str:  # noqa: ANN001
    return abs_url(f"/api/policies/{order_id}/pdf", request)


def ws_url(session_id: str) -> str:
    """给 A 建会话时下发的 ws 地址（C 用；B 也放这里保持单一来源）。"""
    base = public_base_url()
    if base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    elif base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    return f"{base}/ws/chat/{session_id}" if base else f"/ws/chat/{session_id}"
