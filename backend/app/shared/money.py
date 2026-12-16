"""金额工具（契约 9.2）。

约定：
- 对外 JSON：保额 = 整数元；保费 = 保留 2 位小数的**字符串**（"3250.50"）；
- 数据库内部：金额一律存**分**（int），彻底避开浮点误差；
- 计算过程：Decimal，禁止 float 参与金额运算。

用法：
    from app.shared.money import D, to_cents, from_cents, fmt, money
    total = D("0")
    total += money(price)
    payload["total"] = fmt(total)
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Union

Number = Union[int, float, str, Decimal]

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def D(value: Any, default: str = "0") -> Decimal:
    """任意输入转 Decimal，非法输入给 default（不抛错，便于容错）。"""
    if isinstance(value, Decimal):
        return value
    if value is None or value == "":
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return Decimal(default)


def money(value: Any) -> Decimal:
    """量化到分（四舍五入）。"""
    return D(value).quantize(CENT, rounding=ROUND_HALF_UP)


def fmt(value: Any) -> str:
    """Decimal/数字 -> 两位小数字符串（前端与契约唯一格式）。"""
    return str(money(value))


def fmt_cents(cents: int) -> str:
    return str(money(Decimal(int(cents or 0)) / 100))


def to_cents(value: Any) -> int:
    """Decimal/字符串 -> 分（int），入库用。"""
    return int((money(value) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def from_cents(cents: Any) -> Decimal:
    return money(Decimal(int(cents or 0)) / 100)


def sum_money(values) -> Decimal:  # noqa: ANN001
    total = ZERO
    for v in values:
        total += money(v)
    return money(total)


def percent(value: Any, rate: Any) -> Decimal:
    """value × rate，保留分。"""
    return money(D(value) * D(rate))
