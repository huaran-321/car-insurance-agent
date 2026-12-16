"""险种代码字典 —— 全项目唯一来源（契约 5.3 / 9.2）。

合并自 C 版与 B 交付包版：以 B 的 COVERAGES 为权威（报价引擎/核保/保单都读它），
C 侧旧接口 COVERAGE_CODES / display / is_valid / COMMON_COMBOS 以 shim 形式保留：
- COVERAGE_CODES[code]["requires"] = 附加险挂靠主险（B 的 parent）；
- amount_options 为 C 侧收集的保额档位（LLM 追问与硬规则校验用）；
- '禁默认' 字段（三者保额/险种组合/起保日）由收集规则代码强制，不进本字典。
改这里 = 改契约，必须在群里确认。
"""
from __future__ import annotations

from typing import Final

COVERAGES: Final[dict[str, dict]] = {
    "jqx": {
        "name": "交强险", "category": "jqx", "amount_type": "none", "parent": None,
        "remark": "国家强制，只赔对方；基础保费 950（6座以下）/1100（6座及以上），按交强 NCD 浮动",
    },
    "szx": {
        "name": "商业第三者责任险", "category": "commercial", "amount_type": "coverage", "parent": None,
        "remark": "赔第三方人伤与财产；常见保额档 100万/200万/300万，禁止默认保额，必须问客户",
    },
    "csx": {
        "name": "车损险", "category": "commercial", "amount_type": "coverage", "parent": None,
        "remark": "2020综改后车损已含涉水/自燃/盗抢/玻璃/无法找到第三方；车龄>15年不予承保",
    },
    "zwx": {
        "name": "车上人员责任险（座位险）", "category": "commercial", "amount_type": "per_seat", "parent": None,
        "remark": "跟车不跟人，amount 为每座保额（1万/5万/10万）",
    },
    "ybw_szx": {
        "name": "医保外医疗费用责任险（三者）", "category": "addon", "amount_type": "coverage", "parent": "szx",
        "remark": "附加在三者下，覆盖医保目录外用药",
    },
    "ybw_zw": {
        "name": "医保外医疗费用责任险（座位）", "category": "addon", "amount_type": "per_seat", "parent": "zwx",
        "remark": "附加在座位险下，每座保额",
    },
    "jjr_fb": {
        "name": "法定节假日限额翻倍险", "category": "addon", "amount_type": "none", "parent": "szx",
        "remark": "仅家用车可投，节假日三者限额翻倍",
    },
    "hhx": {
        "name": "车身划痕损失险", "category": "addon", "amount_type": "coverage", "parent": "csx",
        "remark": "按车价档定价，新车常用",
    },
    "dbx": {
        "name": "修理期间费用补偿险（代步/停驶）", "category": "addon", "amount_type": "none", "parent": "csx",
        "remark": "单日补偿额度×天数，简化按固定价",
    },
    "jsfwj": {
        "name": "精神损害抚慰金责任险", "category": "addon", "amount_type": "coverage", "parent": "szx",
        "remark": "附加在三者或座位下",
    },
    "zdxlc": {
        "name": "指定修理厂特约条款", "category": "addon", "amount_type": "none", "parent": "csx",
        "remark": "综改后基本并入车损，B 侧仅作可选加价项",
    },
    "jcx_person": {
        "name": "驾乘意外险（跟人）", "category": "addon", "amount_type": "per_seat", "parent": None,
        "remark": "意外险，绑定人；保额可到几十万",
    },
    "jcx_vehicle": {
        "name": "驾乘意外险（跟车）", "category": "addon", "amount_type": "per_seat", "parent": None,
        "remark": "意外险，绑定车；按核载座位数计",
    },
    "czhwx": {
        "name": "车上货物责任险", "category": "addon", "amount_type": "coverage", "parent": "szx",
        "remark": "货车专属，违禁品免责",
    },
    "zzfw": {
        "name": "增值服务特约条款（救援/代驾/代送检）", "category": "addon", "amount_type": "none", "parent": "csx",
        "remark": "部分保司赠送，B 侧作为可选付费包",
    },
    "cct": {
        "name": "车船税", "category": "tax", "amount_type": "none", "parent": None,
        "remark": "按排量档位代收，新能源免征；属代收税费，不参与折扣",
    },
}

#: 主险（除交强外，至少选一项才能出商业报价）
COMMERCIAL_MAIN: Final[tuple[str, ...]] = ("szx", "csx", "zwx", "jcx_person", "jcx_vehicle")
#: 计算顺序（前列后列），保证报价单明细稳定，前端 diff 不跳行
ORDER: Final[tuple[str, ...]] = (
    "jqx", "cct", "szx", "csx", "zwx", "ybw_szx", "ybw_zw", "jjr_fb", "hhx", "dbx",
    "jsfwj", "zdxlc", "jcx_person", "jcx_vehicle", "czhwx", "zzfw",
)

#: C 侧保额档位（元）：LLM 追问/硬规则校验用；None 表示按标的定价
AMOUNT_OPTIONS: Final[dict[str, list[int]]] = {
    "szx": [500000, 1000000, 1500000, 2000000, 3000000, 5000000],
    "zwx": [10000, 20000, 50000, 100000],
    "jcx_person": [100000, 300000, 500000, 1000000],
    "jcx_vehicle": [100000, 300000, 500000, 1000000],
    "hhx": [2000, 5000, 10000, 20000],
    "jsfwj": [10000, 20000, 50000],
}

#: C 旧接口：code -> 元信息（含 requires / amount_options）
COVERAGE_CODES: Final[dict[str, dict]] = {
    code: {
        **meta,
        "requires": meta.get("parent"),
        **({"amount_options": AMOUNT_OPTIONS[code]} if code in AMOUNT_OPTIONS else {}),
    }
    for code, meta in COVERAGES.items()
}

# 常见组合别名（口语→代码集，知识库 Sheet1 的硬编码兜底子集）
COMMON_COMBOS: Final[dict[str, list[str]]] = {
    "交三": ["jqx", "szx"],
    "交三+车损": ["jqx", "szx", "csx"],
    "含损": ["csx"],
}


def is_valid(code: str) -> bool:
    return code in COVERAGES


def name_of(code: str) -> str:
    return COVERAGES.get(code, {}).get("name", code)


# C 旧接口别名
display = name_of


def amount_type(code: str) -> str:
    return COVERAGES.get(code, {}).get("amount_type", "none")


def requires_amount(code: str) -> bool:
    return amount_type(code) != "none"


def sort_key(code: str) -> int:
    try:
        return ORDER.index(code)
    except ValueError:
        return len(ORDER)


def to_public_list() -> list[dict]:
    """给 A 渲染下拉、给 C 注入 system prompt 用。"""
    return [{"code": c, **meta} for c, meta in COVERAGE_CODES.items()]
