"""请求/响应模型（契约 5.3 字段名，一个字母都不能改）。

宽容策略：
- `extra="allow"`：C 顺手多传 session_id / request_id / user_id 不会 400；
- 金额同时接受 int 和 "2000000" 字符串（A 的表单可能给字符串）；
- 时间接受 "2026-11-10" 和 "2026-11-10T00:00:00+08:00"。
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True, str_strip_whitespace=True)


def _to_int(v: Any) -> Optional[int]:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    text = str(v).strip().replace(",", "").replace("元", "")
    mult = 1
    if text.endswith("万"):
        text = text[:-1].strip()
        mult = 10000
    try:
        return int(round(float(text) * mult))
    except (TypeError, ValueError):
        return None


class VehicleIn(StrictModel):
    plate: str = Field(..., description="车牌，如 冀A12345")
    vin: Optional[str] = None
    model: Optional[str] = Field(None, description="品牌型号，如 大众朗逸")
    register_date: Optional[str] = Field(None, description="注册日期 YYYY-MM-DD")
    use_nature: str = Field("家庭自用", description="家庭自用/营运/网约/出租/货运/企业非营业")
    is_new_energy: bool = False
    seat_count: int = 5
    purchase_price: Optional[int] = Field(None, description="购置价（元），无车型库匹配时兜底用")
    displacement: Optional[int] = Field(None, description="排量（0.1L 为单位，16=1.6L），B 侧扩展字段，可不传")
    engine_no: Optional[str] = None
    first_register_date: Optional[str] = None

    @field_validator("purchase_price", "displacement", mode="before")
    @classmethod
    def _intify(cls, v):  # noqa: ANN001
        return _to_int(v)

    @field_validator("seat_count", mode="before")
    @classmethod
    def _seat(cls, v):  # noqa: ANN001
        return _to_int(v) or 5

    @property
    def plate_normalized(self) -> str:
        return (self.plate or "").strip().upper().replace(" ", "")


class PersonIn(StrictModel):
    name: Optional[str] = None
    id_number: Optional[str] = None
    phone: Optional[str] = None
    type: Optional[str] = Field(None, description="insured.type: personal/company")
    relation: Optional[str] = None


class PlanItemIn(StrictModel):
    code: str
    amount: Optional[int] = None

    @field_validator("amount", mode="before")
    @classmethod
    def _intify(cls, v):  # noqa: ANN001
        return _to_int(v)


class LastYearIn(StrictModel):
    claims: int = 0
    ncd: Optional[float] = Field(None, description="上年 NCD（0.6~2.0 或 60~200 百分数）")
    violation: int = 0
    insurer: Optional[str] = None
    policy_no: Optional[str] = None
    expired_date: Optional[str] = None
    clean_years: Optional[int] = None


class QuoteRequest(StrictModel):
    vehicle: VehicleIn
    plan_items: list[PlanItemIn]
    insurer_id: str
    start_date: str = Field(..., description="起保日期，ISO8601 或 YYYY-MM-DD")
    owner: Optional[PersonIn] = None
    holder: Optional[PersonIn] = None
    insured: Optional[PersonIn] = None
    last_year: Optional[LastYearIn] = None
    session_id: Optional[str] = Field(None, description="C 传入，用于审计串联")
    request_id: Optional[str] = None


class CompareRequest(QuoteRequest):
    # 覆盖父类的必填：比价是"逐家算一遍"，保司由 insurer_ids 或默认 6 家决定，
    # 单数 insurer_id 只在循环里被覆盖（services/quote.py），传了也不生效，故置为可选。
    insurer_id: Optional[str] = Field(
        None, description="比价无需指定；仅为兼容旧调用方保留，传入值会被忽略"
    )
    insurer_ids: Optional[list[str]] = Field(None, description="为空则用默认 6 家")

    @field_validator("insurer_ids", mode="before")
    @classmethod
    def _single_to_list(cls, v):  # noqa: ANN001
        if isinstance(v, str):
            return [v]
        return v


class UnderwritingRequest(StrictModel):
    quote_id: str
    holder_info: Optional[PersonIn] = None
    images: list[str] = Field(default_factory=list, description="证件/资料 file_id 或 URL")
    session_id: Optional[str] = None
    request_id: Optional[str] = None
    # 可选覆盖项（历史保单里没有的字段，由 C 补齐）
    vehicle: Optional[VehicleIn] = None


class MaterialsRequest(StrictModel):
    files: list[str] = Field(default_factory=list)
    note: Optional[str] = None
    session_id: Optional[str] = None
    request_id: Optional[str] = None


class OrderRequest(StrictModel):
    quote_id: str
    underwriting_id: Optional[str] = None
    session_id: Optional[str] = None
    user_id: Optional[str] = None
    request_id: Optional[str] = None


class PaymentCallbackRequest(StrictModel):
    order_id: str
    status: Literal["success", "failed", "cancelled", "paid"] = "success"
    token: Optional[str] = None
    channel: str = "mock"
    amount: Optional[str] = None
    request_id: Optional[str] = None


class PayRequest(StrictModel):
    channel: str = "mock"


class BatchQuoteItem(StrictModel):
    plate: str
    vehicle: VehicleIn
    plan_items: list[PlanItemIn]
    insurer_ids: Optional[list[str]] = None
    session_id: Optional[str] = None
    last_year: Optional[LastYearIn] = None
    start_date: Optional[str] = None


class BatchQuoteRequest(StrictModel):
    items: list[BatchQuoteItem] = Field(default_factory=list)
    request_id: Optional[str] = None
