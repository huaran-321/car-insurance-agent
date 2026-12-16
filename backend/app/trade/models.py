"""交易域表结构（契约 6.2）。

金额存储策略：**分（int）**。理由：SQLite 的 NUMERIC 底层是浮点，金额用 Decimal 会被
悄悄降级；存分则全程整数，输出时统一 `money.fmt_cents()` 转 "3250.50"。
保额（amount）本身就是整数元，直接存 int。

表名统一 `trade_` 前缀？—— 不。契约 6.2 已冻结表名（insurers/quotes/...），
C 的会话域表（sessions/messages/...）不冲突，保持契约原样。
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..shared.db import Base
from ..shared.timeutil import now


class Insurer(Base):
    """保司（40+ 家，名称取自知识库 Sheet2「保司口语映射」）。"""

    __tablename__ = "insurers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    short_name: Mapped[str] = mapped_column(String(32), default="")
    aliases: Mapped[Optional[str]] = mapped_column(String(255))  # "人保/PICC/人民保险"
    coeff_min: Mapped[int] = mapped_column(Integer, default=65)  # 百分数存整，65 = 0.65
    coeff_max: Mapped[int] = mapped_column(Integer, default=110)
    enabled: Mapped[int] = mapped_column(Integer, default=1)
    sort_no: Mapped[int] = mapped_column(Integer, default=100)

    def coeff_range(self) -> tuple[float, float]:
        return self.coeff_min / 100.0, self.coeff_max / 100.0


class BasePremium(Base):
    """车型基准纯风险保费（车损险锚点）。查不到车型时按购置价×费率兜底。"""

    __tablename__ = "base_premiums"

    model: Mapped[str] = mapped_column(String(64), primary_key=True)
    base_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    purchase_price: Mapped[int] = mapped_column(Integer, default=0)
    displacement: Mapped[int] = mapped_column(Integer, default=16)  # 0.1L 为单位：16 = 1.6L


class Vehicle(Base):
    """车辆档案（同车牌重复投保时复用，B 侧维护）。"""

    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plate: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    vin: Mapped[Optional[str]] = mapped_column(String(32))
    model: Mapped[Optional[str]] = mapped_column(String(64))
    register_date: Mapped[Optional[datetime]] = mapped_column(DateTime)
    use_nature: Mapped[Optional[str]] = mapped_column(String(32))
    is_new_energy: Mapped[int] = mapped_column(Integer, default=0)
    seat_count: Mapped[int] = mapped_column(Integer, default=5)
    purchase_price: Mapped[int] = mapped_column(Integer, default=0)
    displacement: Mapped[Optional[int]] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Plan(Base):
    """投保方案：一个会话对一个保司一条方案，是 quote 的父。"""

    __tablename__ = "plans"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    insurer_id: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(16), default="draft")  # draft/quoted/ordered
    vehicle_plate: Mapped[Optional[str]] = mapped_column(String(16))
    items_json: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    items: Mapped[list["PlanItem"]] = relationship(back_populates="plan", cascade="all, delete-orphan")


class PlanItem(Base):
    __tablename__ = "plan_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plan_id: Mapped[str] = mapped_column(String(40), ForeignKey("plans.id", ondelete="CASCADE"), index=True)
    code: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Optional[int]] = mapped_column(Integer)  # 保额（元），per_seat 为每座
    premium_cents: Mapped[int] = mapped_column(Integer, default=0)

    plan: Mapped[Plan] = relationship(back_populates="items")


class Quote(Base):
    """报价单。valid_until=24h（契约 9.3），过期走 34 号接口重报。"""

    __tablename__ = "quotes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(40), ForeignKey("plans.id"), index=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    insurer_id: Mapped[str] = mapped_column(String(32), index=True)
    plate: Mapped[Optional[str]] = mapped_column(String(16), index=True)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    items_json: Mapped[str] = mapped_column(Text, nullable=False)
    request_json: Mapped[str] = mapped_column(Text, nullable=False)  # 原样存请求，34 号刷新用
    vehicle_json: Mapped[Optional[str]] = mapped_column(Text)
    holder_json: Mapped[Optional[str]] = mapped_column(Text)
    insured_json: Mapped[Optional[str]] = mapped_column(Text)
    calc_json: Mapped[Optional[str]] = mapped_column(Text)  # 系数明细，便于解释保费
    status: Mapped[str] = mapped_column(String(16), default="active")  # active/expired/ordered
    valid_until: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Underwriting(Base):
    __tablename__ = "underwritings"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    quote_id: Mapped[str] = mapped_column(String(40), ForeignKey("quotes.id"), index=True)
    status: Mapped[str] = mapped_column(String(24), default="pending")  # pending/pass/fail/need_inspection
    reason: Mapped[Optional[str]] = mapped_column(String(255))
    reason_code: Mapped[Optional[str]] = mapped_column(String(32))
    materials_json: Mapped[Optional[str]] = mapped_column(Text)
    required_json: Mapped[Optional[str]] = mapped_column(Text)
    manual_review: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Order(Base):
    """订单：quote_id 唯一约束防重复下单（契约 9.3）。"""

    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    quote_id: Mapped[str] = mapped_column(String(40), ForeignKey("quotes.id"), unique=True, index=True)
    underwriting_id: Mapped[Optional[str]] = mapped_column(String(40), index=True)
    session_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    plate: Mapped[Optional[str]] = mapped_column(String(16), index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)  # pending/paid/failed/cancelled
    pay_token: Mapped[str] = mapped_column(String(64), default="")
    payment_url: Mapped[Optional[str]] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(DateTime)


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(40), ForeignKey("orders.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    channel: Mapped[str] = mapped_column(String(16), default="mock")
    callback_json: Mapped[Optional[str]] = mapped_column(Text)
    paid_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    __table_args__ = (Index("ix_payments_order", "order_id", "status"),)


class Policy(Base):
    __tablename__ = "policies"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(40), ForeignKey("orders.id"), unique=True, index=True)
    policy_no: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    plate: Mapped[Optional[str]] = mapped_column(String(16), index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    detail_json: Mapped[str] = mapped_column(Text, nullable=False)
    pdf_path: Mapped[Optional[str]] = mapped_column(String(512))
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class HistoryPolicy(Base):
    """老用户"去年保单"种子数据（10~20 条，含答辩演示专用车牌）。"""

    __tablename__ = "history_policies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    plate: Mapped[str] = mapped_column(String(16), index=True)
    vin: Mapped[Optional[str]] = mapped_column(String(32), index=True)
    holder_name: Mapped[Optional[str]] = mapped_column(String(32))
    insured_name: Mapped[Optional[str]] = mapped_column(String(32))
    insurer_id: Mapped[Optional[str]] = mapped_column(String(32))
    policy_no: Mapped[Optional[str]] = mapped_column(String(40))
    year_items_json: Mapped[Optional[str]] = mapped_column(Text)
    claims: Mapped[int] = mapped_column(Integer, default=0)  # 上年出险次数 -> NCD
    ncd: Mapped[int] = mapped_column(Integer, default=100)  # 百分数：60 = 0.60
    violation: Mapped[int] = mapped_column(Integer, default=0)  # 交通违法次数
    expired_date: Mapped[Optional[datetime]] = mapped_column(DateTime)
    model: Mapped[Optional[str]] = mapped_column(String(64))
    purchase_price: Mapped[int] = mapped_column(Integer, default=0)
    register_date: Mapped[Optional[datetime]] = mapped_column(DateTime)
    seat_count: Mapped[int] = mapped_column(Integer, default=5)
    use_nature: Mapped[str] = mapped_column(String(32), default="家庭自用")
    remark: Mapped[Optional[str]] = mapped_column(String(255))

    __table_args__ = (Index("ix_history_plate_vin", "plate", "vin"),)


#: 便于 `create_all(*TRADE_TABLES)` 只建交易域表，不干扰 C 的建表流程
TRADE_TABLES = (
    Insurer.__table__,
    BasePremium.__table__,
    Vehicle.__table__,
    Plan.__table__,
    PlanItem.__table__,
    Quote.__table__,
    Underwriting.__table__,
    Order.__table__,
    Payment.__table__,
    Policy.__table__,
    HistoryPolicy.__table__,
)
