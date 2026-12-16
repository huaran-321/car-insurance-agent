"""保费计算核心。

一条报价单 = 交强 + 车船税 + 商业主险 + 附加险，逐项给出金额与说明，
前端可以直接逐行渲染，LLM 也可以拿 calc.factors 解释"为什么这么贵"（CP-018）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Optional

from ...shared import coverage_codes
from ...shared.error_codes import BIZ_VALIDATION_FAILED, PARAM_ERROR
from ...shared.envelope import BizError
from ...shared.money import D, ZERO, money
from ...shared.timeutil import iso, parse_dt, years_between

from . import rates


@dataclass
class QuoteItem:
    code: str
    coverage: str
    amount: Optional[int]
    premium: Decimal
    category: str = "commercial"
    note: str = ""

    def to_public(self) -> dict:
        from ...shared.money import fmt

        return {
            "code": self.code,
            "coverage": self.coverage,
            "category": self.category,
            "amount": self.amount,
            "premium": fmt(self.premium),
            "note": self.note,
        }


@dataclass
class PricingResult:
    items: list[QuoteItem] = field(default_factory=list)
    total: Decimal = ZERO
    calc: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def item(self, code: str) -> Optional[QuoteItem]:
        return next((i for i in self.items if i.code == code), None)

    def premium_of(self, code: str) -> Decimal:
        it = self.item(code)
        return it.premium if it else ZERO

    @property
    def jqx_premium(self) -> Decimal:
        return self.premium_of("jqx")

    @property
    def commercial_premium(self) -> Decimal:
        return money(
            sum(
                (i.premium for i in self.items if i.category in ("commercial", "addon")),
                ZERO,
            )
        )

    @property
    def tax(self) -> Decimal:
        return self.premium_of("cct")


# --------------------------------------------------------------------------- #
# 系数
# --------------------------------------------------------------------------- #
def _clean_years(last_year: Optional[dict], claims: int) -> int:
    """连续未出险年数：优先用历史保单给的 ncd 反推，否则按出险次数估。"""
    if not last_year:
        return 1 if claims == 0 else 0
    raw = last_year.get("clean_years")
    if raw is not None:
        return max(0, int(raw))
    if claims == 0:
        return 2  # 演示默认：上年无出险 → 连续 2 年（0.70）
    return 0


def commercial_ncd(last_year: Optional[dict]) -> tuple[Decimal, str]:
    claims = int((last_year or {}).get("claims") or 0)
    if claims == 0:
        raw = (last_year or {}).get("ncd")
        if raw:
            val = D(raw)
            if val > 5:  # 百分数存储（85 = 0.85）
                val = val / 100
            val = max(Decimal("0.60"), min(Decimal("1.00"), val))
            return val, f"上年无出险，按历史 NCD {val:.2f}"
        years = _clean_years(last_year, claims)
        years = min(3, max(0, years))
        val = rates.COMMERCIAL_NCD_BY_CLEAN_YEARS[years]
        return val, f"连续 {years} 年未出险，NCD {val:.2f}"
    table = rates.COMMERCIAL_NCD_BY_CLAIMS
    key = min(5, max(1, claims))
    val = table[key]
    return val, f"上年出险 {claims} 次，NCD 上浮至 {val:.2f}"


def jqx_ncd(last_year: Optional[dict]) -> tuple[Decimal, str]:
    claims = int((last_year or {}).get("claims") or 0)
    if claims == 0:
        years = _clean_years(last_year, claims)
        if years >= 3:
            return rates.JQX_NCD_CLEAN_3Y, "连续 3 年未出险，交强下浮 30%"
        if years >= 2:
            return rates.JQX_NCD_CLEAN_2Y, "连续 2 年未出险，交强下浮 20%"
        return rates.JQX_NCD_BY_CLAIMS[0], "上年未出险，交强下浮 10%"
    return rates.JQX_NCD_BY_CLAIMS[min(5, max(1, claims))], f"上年有责事故 {claims} 次，交强上浮"


def violation_coeff(last_year: Optional[dict]) -> tuple[Decimal, str]:
    v = int((last_year or {}).get("violation") or 0)
    if v <= 0:
        return Decimal("1.00"), "无交通违法记录"
    coeff = min(Decimal("1.30"), Decimal("1.00") + Decimal("0.10") * v)
    return money(coeff), f"交通违法 {v} 次，系数 {coeff:.2f}"


OPERATION_KEYWORDS = ("营运", "网约", "出租", "货运", "租赁")


def is_operation_use(use_nature: str) -> bool:
    """是否营运性质。注意 "非营运" 含子串 "营运"，必须先排除。"""
    text = (use_nature or "").strip()
    if not text or "非营运" in text or "非营业" in text:
        return False
    return any(k in text for k in OPERATION_KEYWORDS)


def use_nature_factor(use_nature: str) -> tuple[Decimal, str]:
    text = (use_nature or "家庭自用").strip()
    if is_operation_use(text):
        return Decimal("1.60"), f"使用性质为{text}，商业险费率上浮 60%"
    if any(k in text for k in ("企业", "非营业", "单位")):
        return Decimal("1.02"), f"使用性质为{text}"
    return Decimal("1.00"), f"使用性质为{text}"


def _risk_score(vehicle_age: float, claims: int, use_nature: str, is_new_energy: bool) -> Decimal:
    score = Decimal("0.50")
    if vehicle_age > 10:
        score += Decimal("0.20")
    elif vehicle_age > 6:
        score += Decimal("0.10")
    elif vehicle_age < 3 and claims == 0:
        score -= Decimal("0.10")
    if claims >= 2:
        score += Decimal("0.20")
    elif claims == 1:
        score += Decimal("0.10")
    if any(k in (use_nature or "") for k in ("营运", "网约", "出租", "货运")):
        score += Decimal("0.15")
    if is_new_energy:
        score += Decimal("0.05")
    return max(Decimal("0"), min(Decimal("1"), score))


def own_coefficient(insurer: dict, risk: Decimal) -> tuple[Decimal, str]:
    lo = D(insurer.get("coeff_min"), "100")
    hi = D(insurer.get("coeff_max"), "110")
    if lo > 5:  # 百分数存储
        lo, hi = lo / 100, hi / 100
    if hi < lo:
        lo, hi = hi, lo
    val = money(lo + (hi - lo) * risk)
    return val, f"{insurer.get('name', insurer.get('id'))} 自主定价系数 {val:.3f}（风险分 {risk:.2f}）"


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #
def _to_int_amount(code: str, raw: Any) -> Optional[int]:
    if raw is None or raw == "":
        return None
    try:
        val = int(Decimal(str(raw)))
    except Exception as exc:  # noqa: BLE001
        raise BizError(PARAM_ERROR, f"险种 {code} 的保额必须是整数元") from exc
    if val <= 0:
        raise BizError(PARAM_ERROR, f"险种 {code} 的保额必须大于 0")
    return val


def _lookup_base(
    vehicle_model: str, purchase_price: int, base_map: dict[str, tuple[int, int, int]]
) -> tuple[Decimal, int, str]:
    """返回 (基准纯风险保费元, 参考车价, 匹配说明)。"""
    model = (vehicle_model or "").strip()
    hit = None
    if model:
        if model in base_map:
            hit = (model, *base_map[model])
        else:
            # 只允许「车型库名称出现在用户输入里」，并取最长命中，避免 "五菱宏光" 落到 "五菱宏光MINIEV"
            candidates = [k for k in base_map if k and k in model]
            if candidates:
                key = max(candidates, key=len)
                hit = (key, *base_map[key])
    if hit:
        key, base_cents, ref_price, _disp = hit
        base = D(base_cents) / 100
        note = f"车型库命中「{key}」"
        if ref_price and purchase_price:
            ratio = D(purchase_price) / D(ref_price)
            ratio = max(Decimal("0.70"), min(Decimal("1.60"), ratio))
            base = money(base * ratio)
            note += f"，按车价比例 {ratio:.2f} 调整"
        return base, int(ref_price or purchase_price or 0), note
    price = int(purchase_price or 0)
    if price <= 0:
        raise BizError(BIZ_VALIDATION_FAILED, "车型未在车型库中，且未提供购置价，无法计算车损险保费")
    base = money(D(price) * rates.FALLBACK_CSX_RATE)
    return base, price, "车型库未命中，按购置价×1.28% 兜底"


def _szx_base(amount: int) -> Decimal:
    for cap, base in rates.SZX_BASE_BY_AMOUNT:
        if amount <= cap:
            return base
    base = D(rates.SZX_ANCHOR_BASE) * (
        D(amount) / D(rates.SZX_ANCHOR_AMOUNT)
    ) ** rates.SZX_POWER
    return money(base)


def _vehicle_tax(displacement: Optional[int], is_new_energy: bool) -> tuple[int, str]:
    if is_new_energy:
        return 0, "新能源车免征车船税"
    disp = int(displacement or rates.VEHICLE_TAX_DEFAULT_DISPLACEMENT)
    for cap, amount in rates.VEHICLE_TAX_TIERS:
        if disp <= cap:
            return amount, f"排量 {disp / 10:.1f}L 档，车船税 {amount} 元"
    return rates.VEHICLE_TAX_TIERS[-1][1], "排量超大，按最高档车船税"


def _hhx_premium(price: int) -> Decimal:
    for cap, premium in rates.HHX_TIERS:
        if price <= cap:
            return premium
    return rates.HHX_TIERS[-1][1]


def deterministic_rand(seed: str) -> float:
    """确定性伪随机（0~1）。同参数永远同结果——演示可复现、测试可断言。"""
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return int(digest[:12], 16) / float(0xFFFFFFFFFFFF)


# --------------------------------------------------------------------------- #
# 主入口
# --------------------------------------------------------------------------- #
def calculate(
    *,
    vehicle: dict,
    plan_items: list[dict],
    insurer: dict,
    start_date: Any,
    last_year: Optional[dict] = None,
    base_map: Optional[dict[str, tuple[int, int, int]]] = None,
) -> PricingResult:
    """算一份报价单。

    vehicle   : {plate, model, register_date, use_nature, is_new_energy, seat_count,
                 purchase_price, displacement}
    plan_items: [{"code": "szx", "amount": 2000000}, ...]（保险行业协会险种代码）
    insurer   : {id, name, coeff_min, coeff_max}
    last_year : {claims, ncd, violation, insurer, policy_no, expired_date}
    base_map  : {车型: (基准保费分, 参考车价元, 排量)}，由 service 层从 DB 读出
    """
    if not plan_items:
        raise BizError(PARAM_ERROR, "plan_items 不能为空")

    base_map = base_map or {}
    start = parse_dt(start_date)
    if start is None:
        raise BizError(PARAM_ERROR, "start_date 格式非法")

    # ---------- 车辆基础信息 ----------
    seat_count = int(vehicle.get("seat_count") or 5)
    if seat_count <= 0 or seat_count > 60:
        raise BizError(BIZ_VALIDATION_FAILED, "座位数不合法")
    is_new_energy = bool(vehicle.get("is_new_energy"))
    use_nature = vehicle.get("use_nature") or "家庭自用"
    purchase_price = int(vehicle.get("purchase_price") or 0)
    register_date = vehicle.get("register_date")
    age = years_between(register_date, start) if register_date else 0.0

    # ---------- 系数 ----------
    ncd, ncd_note = commercial_ncd(last_year)
    jncd, jncd_note = jqx_ncd(last_year)
    vio, vio_note = violation_coeff(last_year)
    nat, nat_note = use_nature_factor(use_nature)
    claims = int((last_year or {}).get("claims") or 0)
    risk = _risk_score(age, claims, use_nature, is_new_energy)
    own, own_note = own_coefficient(insurer, risk)
    commercial_coeff = money(ncd * vio * own)

    result = PricingResult()
    result.calc = {
        "commercial_coeff": f"{commercial_coeff:.4f}",
        "factors": {
            "ncd": f"{ncd:.2f}",
            "jqx_ncd": f"{jncd:.2f}",
            "violation": f"{vio:.2f}",
            "own_pricing": f"{own:.3f}",
            "use_nature": f"{nat:.2f}",
            "vehicle_age_years": round(age, 1),
        },
        "notes": [ncd_note, jncd_note, vio_note, nat_note, own_note],
        "formula": "商业险保费 = 基准纯风险保费 × NCD × 交通违法系数 × 自主定价系数 × 使用性质系数",
        "insurer": {"id": insurer.get("id"), "name": insurer.get("name")},
        "start_date": iso(start),
    }

    codes: list[str] = []
    for raw in plan_items:
        code = str((raw or {}).get("code") or "").strip()
        if not coverage_codes.is_valid(code):
            raise BizError(PARAM_ERROR, f"未知险种代码：{code}")
        if code in codes:
            raise BizError(PARAM_ERROR, f"险种 {code} 重复投保")
        codes.append(code)
    codes.sort(key=coverage_codes.sort_key)
    code_set = set(codes)

    # 车船税随交强险代收（客户不需要单独说"我要交车船税"）
    if "jqx" in code_set and "cct" not in code_set:
        codes.append("cct")
        codes.sort(key=coverage_codes.sort_key)
        code_set.add("cct")

    # ---------- 交强 ----------
    if "jqx" in code_set:
        base = (
            rates.JQX_BASE_6_SEAT_AND_ABOVE
            if seat_count >= 6
            else rates.JQX_BASE_UNDER_6_SEAT
        )
        # 交强险只区分营运/非营运，不能用商业险使用性质系数反推
        jqx_nat = Decimal("1.30") if is_operation_use(use_nature) else Decimal("1.00")
        premium = money(base * jncd * jqx_nat)
        result.items.append(
            QuoteItem(
                code="jqx",
                coverage=coverage_codes.name_of("jqx"),
                amount=None,
                premium=premium,
                category="jqx",
                note=f"基础保费 {base} × 交强NCD {jncd:.2f}" + ("× 营运上浮 1.30" if jqx_nat > 1 else ""),
            )
        )

    # ---------- 车船税 ----------
    if "cct" in code_set:
        tax, tax_note = _vehicle_tax(vehicle.get("displacement"), is_new_energy)
        result.items.append(
            QuoteItem(
                code="cct",
                coverage=coverage_codes.name_of("cct"),
                amount=None,
                premium=D(tax),
                category="tax",
                note=tax_note,
            )
        )

    # ---------- 商业主险 ----------
    csx_amount = None
    if "csx" in code_set:
        base, ref_price, base_note = _lookup_base(vehicle.get("model", ""), purchase_price, base_map)
        actual_value = 0
        if purchase_price:
            depreciation = min(Decimal("0.90"), rates.ANNUAL_DEPRECIATION * D(round(age, 2)))
            actual_value = int(
                money(D(purchase_price) * (Decimal("1") - depreciation) * (1 if not is_new_energy else Decimal("1.05")))
            )
            actual_value = max(
                actual_value, int(money(D(purchase_price) * rates.MIN_RESIDUAL_RATIO))
            )
        else:
            actual_value = ref_price
        csx_amount = _to_int_amount("csx", (next((i for i in plan_items if i.get("code") == "csx"), {}) or {}).get("amount")) or actual_value
        premium = money(base * commercial_coeff * nat)
        note = f"{base_note}；基准纯风险保费 {base} 元 × 系数 {commercial_coeff:.4f}"
        if nat > 1:
            note += f" × 使用性质 {nat:.2f}"
        if age > rates.UW_MAX_VEHICLE_AGE_YEARS:
            result.warnings.append(
                f"车龄 {age:.1f} 年超过 15 年，核保大概率拒保车损险（B3 规则）"
            )
        result.items.append(
            QuoteItem(
                code="csx",
                coverage=coverage_codes.name_of("csx"),
                amount=csx_amount,
                premium=premium,
                category="commercial",
                note=note,
            )
        )

    if "szx" in code_set:
        raw = (next((i for i in plan_items if i.get("code") == "szx"), {}) or {}).get("amount")
        amount = _to_int_amount("szx", raw)
        if amount is None:
            raise BizError(BIZ_VALIDATION_FAILED, "三者险必须明确保额（100万/200万/300万），禁止默认")
        base = _szx_base(amount)
        premium = money(base * commercial_coeff * nat)
        if amount < 1000000:
            result.warnings.append("三者保额低于 100 万，建议至少 200 万（CP-004）")
        result.items.append(
            QuoteItem(
                code="szx",
                coverage=coverage_codes.name_of("szx"),
                amount=amount,
                premium=premium,
                category="commercial",
                note=f"保额 {amount // 10000} 万，基准纯风险保费 {base} 元 × 系数 {commercial_coeff:.4f}",
            )
        )

    if "zwx" in code_set:
        raw = (next((i for i in plan_items if i.get("code") == "zwx"), {}) or {}).get("amount")
        amount = _to_int_amount("zwx", raw)
        if amount is None:
            raise BizError(BIZ_VALIDATION_FAILED, "座位险必须明确每座保额（1万/5万/10万）")
        per_seat_base = money(rates.ZWX_BASE_PER_SEAT_PER_WAN * (D(amount) / 10000))
        base = money(per_seat_base * seat_count)
        premium = money(base * commercial_coeff * nat)
        result.items.append(
            QuoteItem(
                code="zwx",
                coverage=coverage_codes.name_of("zwx"),
                amount=amount,
                premium=premium,
                category="commercial",
                note=f"每座 {amount // 10000} 万 × {seat_count} 座，基准 {base} 元 × 系数 {commercial_coeff:.4f}",
            )
        )

    # ---------- 附加险 ----------
    szx_item = result.item("szx")
    zwx_item = result.item("zwx")
    csx_item = result.item("csx")

    for code in codes:
        if code in {"jqx", "cct", "szx", "csx", "zwx"}:
            continue
        raw = (next((i for i in plan_items if i.get("code") == code), {}) or {}).get("amount")
        premium = ZERO
        amount: Optional[int] = _to_int_amount(code, raw)
        note = ""

        if code == "ybw_szx":
            base_amount = amount or (szx_item.amount if szx_item else 1000000)
            premium = money(max(rates.ADDON_RULES["ybw_szx_min"], D(base_amount) * rates.ADDON_RULES["ybw_szx_rate"]))
            amount = base_amount
            note = f"按三者保额 {base_amount // 10000} 万的 0.05% 计（最低 45 元），不参与折扣"
        elif code == "ybw_zw":
            per_seat = amount or (zwx_item.amount if zwx_item else 10000)
            premium = money(
                max(rates.ADDON_RULES["ybw_zw_min"], D(per_seat) * rates.ADDON_RULES["ybw_zw_rate"] * seat_count)
            )
            amount = per_seat
            note = f"每座 {per_seat // 10000} 万 × {seat_count} 座 × 0.4%（最低 30 元）"
        elif code == "jjr_fb":
            base_premium = szx_item.premium if szx_item else ZERO
            if base_premium == 0:
                raise BizError(BIZ_VALIDATION_FAILED, "节假日翻倍险必须附加在三者险下，请先选择三者险")
            if nat > 1:
                raise BizError(BIZ_VALIDATION_FAILED, "节假日限额翻倍险仅限家庭自用车辆投保")
            premium = money(base_premium * rates.ADDON_RULES["jjr_fb_rate"])
            note = "三者保费的 12%，仅家用车可投"
        elif code == "hhx":
            premium = _hhx_premium(purchase_price or 100000)
            amount = amount or 5000
            note = "按车价档定价（10万以下 300 / 10-20万 420 / 20-30万 550 / 30万以上 720）"
        elif code == "dbx":
            premium = rates.ADDON_RULES["dbx_fixed"]
            note = "单日补偿 100 元 × 最多 10 天，简化固定 200 元"
        elif code == "jsfwj":
            premium = rates.ADDON_RULES["jsfwj_fixed"]
            amount = amount or 100000
            note = "固定 60 元（限额 10 万）"
        elif code == "zdxlc":
            if csx_item is None:
                raise BizError(BIZ_VALIDATION_FAILED, "指定修理厂条款必须附加在车损险下，请先选择车损险")
            premium = money(csx_item.premium * rates.ADDON_RULES["zdxlc_rate"])
            note = "车损保费的 10%"
        elif code in ("jcx_person", "jcx_vehicle"):
            per_seat = amount or 100000
            premium = money(rates.ADDON_RULES["jcx_per_seat"] * seat_count)
            amount = per_seat
            note = f"每座 90 元 × {seat_count} 座（意外险，不参与车险折扣）"
        elif code == "czhwx":
            premium = rates.ADDON_RULES["czhwx_fixed"]
            amount = amount or 20000
            note = "固定 300 元，货车专属"
        elif code == "zzfw":
            premium = rates.ADDON_RULES["zzfw_fixed"]
            note = "增值服务包固定 99 元"

        result.items.append(
            QuoteItem(
                code=code,
                coverage=coverage_codes.name_of(code),
                amount=amount,
                premium=money(premium),
                category=coverage_codes.COVERAGES[code]["category"],
                note=note,
            )
        )

    result.items.sort(key=lambda i: coverage_codes.sort_key(i.code))
    result.total = money(sum((i.premium for i in result.items), ZERO))

    if code_set == {"jqx"}:
        result.warnings.append("仅投保交强险，交强保额有限（死亡伤残 18 万/医疗 1.8 万/财产 2000），建议补充商业三者（CP-002）")
    if is_new_energy and "csx" in code_set:
        result.warnings.append("新能源车适用专属条款，电池自然老化不属于赔付范围（CP-008）")
    return result


def explain(result: PricingResult) -> str:
    """给 LLM 用的自然语言解释（禁止泄露具体自主系数数值的场合可裁剪）。"""
    parts = [result.calc.get("formula", "")]
    notes = result.calc.get("notes") or []
    if notes:
        parts.append("；".join(notes))
    parts.append(f"合计 {result.total} 元（交强 {result.jqx_premium} + 商业 {result.commercial_premium} + 税费 {result.tax}）")
    return "。".join(p for p in parts if p)
