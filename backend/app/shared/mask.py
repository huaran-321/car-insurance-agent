"""脱敏（契约 9.5）：日志、消息记录、审计 detail 一律走这里。

    110101199001011234 -> 110***********1234
    13812345678        -> 138****5678
    张三               -> 张*
"""

from __future__ import annotations

import re
from typing import Any

_ID_RE = re.compile(r"^\d{15}(\d{2}[\dXx])?$")
_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


def mask_id_number(value: Any) -> str:
    s = str(value or "").strip()
    if len(s) < 8:
        return s
    return f"{s[:3]}{'*' * (len(s) - 7)}{s[-4:]}"


def mask_phone(value: Any) -> str:
    s = str(value or "").strip()
    if len(s) != 11:
        return s
    return f"{s[:3]}****{s[-4:]}"


def mask_name(value: Any) -> str:
    s = str(value or "").strip()
    if not s:
        return s
    return s[0] + "*" * max(1, len(s) - 1)


def mask_vin(value: Any) -> str:
    s = str(value or "").strip()
    if len(s) < 8:
        return s
    return f"{s[:4]}{'*' * (len(s) - 8)}{s[-4:]}"


def mask_plate(value: Any) -> str:
    """车牌属于弱隐私，审计里保留前 3 位便于人眼核对。"""
    s = str(value or "").strip()
    if len(s) < 4:
        return s
    return f"{s[:3]}{'*' * (len(s) - 3)}"


_SENSITIVE_KEYS = {
    "id_number": mask_id_number,
    "id_card": mask_id_number,
    "cert_no": mask_id_number,
    "phone": mask_phone,
    "mobile": mask_phone,
    "name": mask_name,
    "holder_name": mask_name,
    "owner_name": mask_name,
    "insured_name": mask_name,
    "vin": mask_vin,
    "bank_account": lambda v: mask_id_number(v),
}


def mask_value(key: str, value: Any) -> Any:
    fn = _SENSITIVE_KEYS.get(key)
    if fn and isinstance(value, (str, int)):
        return fn(value)
    return value


def mask_deep(obj: Any, _depth: int = 0) -> Any:
    """递归脱敏（审计 detail_json / 日志 payload 用）。"""
    if _depth > 6:
        return "…"
    if isinstance(obj, dict):
        return {k: mask_value(k, mask_deep(v, _depth + 1)) if not isinstance(v, (dict, list)) else mask_deep(v, _depth + 1) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_deep(v, _depth + 1) for v in obj[:50]]
    if isinstance(obj, str) and _ID_RE.match(obj):
        return mask_id_number(obj)
    if isinstance(obj, str) and _PHONE_RE.match(obj):
        return mask_phone(obj)
    return obj


# 文本内嵌敏感串（不加首尾锚点）：18 位身份证、11 位手机号
_ID_IN_TEXT = re.compile(r"\d{17}[\dXx]")
_PHONE_IN_TEXT = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def mask_text(text: Any, limit: int = 200) -> str:
    """审计 summary / 监控展示用：截断 + 只遮蔽真正的证件号/手机号。

    注意：绝不能用 mask_name 处理整段话术——那会把任意中文句子打成 "转**********"，
    让人看不懂内容（历史缺陷）。
    """
    s = str(text or "")
    s = _ID_IN_TEXT.sub(lambda m: mask_id_number(m.group(0)), s)
    s = _PHONE_IN_TEXT.sub(lambda m: mask_phone(m.group(0)), s)
    return s[:limit]
