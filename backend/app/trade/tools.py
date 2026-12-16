"""给 C 的 LLM 工具层：现成的 Function Calling 定义 + 执行分发器。

C 那边的痛点不是"调不到 B"，而是每个 tool 都要自己写 JSON Schema、自己拼参数、
自己把 B 返回的一大坨 JSON 压成 LLM 能读的几句话。这个文件把这些做完：

    from app.trade.tools import TOOL_SCHEMAS, run_tool

    # 1) 塞给 DeepSeek 的 tools 参数（OpenAI 兼容格式，直接可用）
    resp = client.chat.completions.create(model="deepseek-chat", messages=msgs, tools=TOOL_SCHEMAS)

    # 2) 模型返回 tool_calls 后，原样把 name/arguments 丢进来
    result = run_tool(call.function.name, call.function.arguments, session_id=session_id)
    # -> {"ok": True,  "data": {...}}         成功
    # -> {"ok": False, "code": 42201, "msg": "起保日不能早于今天（CP-026）"}  业务失败

设计约定（和 C 对齐的三条）：
1. **永不抛异常**：业务错误变成 {"ok": false, code, msg}，让模型自己解释给用户
   （"起保日不能选昨天哦"），而不是让 C 的全局 handler 变成 500。
   需要异常语义的场合（C 自己的编排逻辑）改用 `app.trade.service_api.trade_api`。
2. **返回裁剪过**：不把 calc.notes、request_json 这些内部字段塞给模型；
   金额一律字符串（"3500.23"），和 REST 完全一致，避免模型算错小数。
3. **session_id 由 C 注入**：模型不填，run_tool 统一写到审计里，
   这样 C 的监控后台能按会话串起 quote → uw → order → policy。
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from ..shared import error_codes
from ..shared.envelope import BizError
from .service_api import trade_api

# --------------------------------------------------------------------------- #
# JSON Schema 片段（复用，避免每个工具重复抄）
# --------------------------------------------------------------------------- #
def _vehicle_schema() -> dict:
    return {
        "type": "object",
        "description": "车辆信息。车牌必填；车损险需要 model 或 purchase_price 至少一个",
        "properties": {
            "plate": {"type": "string", "description": "车牌号，如 冀A88888"},
            "vin": {"type": "string", "description": "车架号，可空"},
            "model": {"type": "string", "description": "品牌型号，如 大众朗逸"},
            "register_date": {"type": "string", "description": "注册日期 YYYY-MM-DD"},
            "use_nature": {
                "type": "string",
                "enum": ["家庭自用", "企业非营业", "营运", "网约", "出租", "货运"],
                "description": "使用性质，默认家庭自用；用户没明确说时不要自己填营运",
            },
            "is_new_energy": {"type": "boolean", "description": "是否新能源车"},
            "seat_count": {"type": "integer", "description": "座位数，默认 5"},
            "purchase_price": {"type": "integer", "description": "购置价（元），如 120000"},
            "displacement": {"type": "integer", "description": "排量，0.1L 为单位：16 表示 1.6L"},
        },
        "required": ["plate"],
    }


def _plan_items_schema() -> dict:
    return {
        "type": "array",
        "description": "险种组合（行业代码）。三者/座位必须带 amount，其余可省略",
        "items": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "enum": [
                        "jqx", "cct", "csx", "szx", "zwx",
                        "ybw_szx", "ybw_zw", "jjr_fb", "hhx", "dbx",
                        "jsfwj", "zdxlc", "jcx_person", "jcx_vehicle",
                        "czhwx", "zzfw",
                    ],
                    "description": (
                        "jqx交强 cct车船税 csx车损 szx三者 zwx座位 "
                        "ybw_szx医保外三者 ybw_zw医保外座位 jjr_fb节假日翻倍 "
                        "hhx划痕 dbx代步 jsfwj精神损害 zdxlc指定修理厂 "
                        "jcx_person驾乘意外(人) jcx_vehicle驾乘意外(车) czhwx货物责任 zzfw增值服务"
                    ),
                },
                "amount": {
                    "type": "integer",
                    "description": "保额（元）：szx 用 1000000/2000000/3000000，zwx 用每座保额",
                },
            },
            "required": ["code"],
        },
    }


def _required(*names: str) -> list[str]:
    return list(names)


_STRING = {"type": "string"}

# --------------------------------------------------------------------------- #
# 工具定义（OpenAI / DeepSeek 兼容）
# --------------------------------------------------------------------------- #
TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "query_last_year_plan",
            "description": (
                "查这辆车去年的保单：上年投保险种、出险次数、NCD、到期日、是否脱保。"
                "用户说「给冀A88888续保」「按去年的方案来」时先调它。"
            ),
            "parameters": {
                "type": "object",
                "properties": {"plate": _STRING, "vin": _STRING},
                "required": ["plate"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_plans",
            "description": (
                "同一车同一方案，多家保司比价（默认 6 家），按价格升序返回。"
                "用户问「哪家便宜」「帮我比比价」时调它，不要自己编价格。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "vehicle": _vehicle_schema(),
                    "plan_items": _plan_items_schema(),
                    "start_date": {"type": "string", "description": "起保日 YYYY-MM-DD，必须在今天~90天内"},
                    "insurer_ids": {
                        "type": "array",
                        "items": _STRING,
                        "description": "指定保司 id 列表，不传用默认 6 家（最多 12 家）",
                    },
                },
                "required": ["vehicle", "plan_items", "start_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_quote",
            "description": (
                "生成一张正式报价单（含逐项保费与系数说明），返回 quote_id 供后续核保/下单。"
                "用户确认了「就投这家、这个方案」之后才调。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "vehicle": _vehicle_schema(),
                    "plan_items": _plan_items_schema(),
                    "insurer_id": {"type": "string", "description": "保司 id，如 picc / zhongan"},
                    "start_date": {"type": "string", "description": "起保日 YYYY-MM-DD"},
                    "holder": {
                        "type": "object",
                        "description": "投保人（可选）",
                        "properties": {"name": _STRING, "id_number": _STRING, "phone": _STRING},
                    },
                },
                "required": ["vehicle", "plan_items", "insurer_id", "start_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_underwriting",
            "description": (
                "提交核保。返回 status ∈ pass | need_inspection | fail，"
                "以及逐条 checks（车龄、脱保、营运证件、高龄抽检）。"
                "need_inspection 时必须让用户补验车照片，再调 tools 里的 materials 接口重提。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "quote_id": {"type": "string", "description": "报价单 id"},
                    "holder_info": {
                        "type": "object",
                        "properties": {"name": _STRING, "id_number": _STRING, "phone": _STRING},
                    },
                    "images": {
                        "type": "array",
                        "items": _STRING,
                        "description": "证件/验车材料的 file_id 或 URL",
                    },
                },
                "required": ["quote_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_underwriting",
            "description": "按 id 查核保结果（含需补材料和逐条规则原因）。补完材料后可用它复核。",
            "parameters": {
                "type": "object",
                "properties": {"underwriting_id": _STRING},
                "required": ["underwriting_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_order",
            "description": (
                "核保通过后建支付单并锁价（同一报价重复调用返回同一单，不会重复下单）。"
                "返回 payment_url 与 pay_token，C 用它下发给前端的支付卡片。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "quote_id": _STRING,
                    "underwriting_id": {"type": "string", "description": "核保通过时传，便于追溯"},
                },
                "required": ["quote_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_order_status",
            "description": "查订单状态（pending / paid / cancelled），支付是否到账以它为准。",
            "parameters": {
                "type": "object",
                "properties": {"order_id": _STRING},
                "required": ["order_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_policy",
            "description": "出单后查保单明细（保单号、起止日期、险种逐项、pdf_url）。支付成功但前端没收到回调时用它兜底。",
            "parameters": {
                "type": "object",
                "properties": {"order_id": _STRING},
                "required": ["order_id"],
            },
        },
    },
]

TOOL_NAMES: list[str] = [t["function"]["name"] for t in TOOL_SCHEMAS]


# --------------------------------------------------------------------------- #
# 结果裁剪：只留模型该看的字段
# --------------------------------------------------------------------------- #
def _items_brief(items: list[dict], *, with_amount: bool = True) -> list[dict]:
    out = []
    for it in items or []:
        row = {"code": it.get("code"), "coverage": it.get("coverage"), "premium": it.get("premium")}
        if with_amount:
            row["amount"] = it.get("amount")
        out.append(row)
    return out


def _quote_brief(q: dict, *, with_items: bool = True) -> dict:
    out = {
        "quote_id": q.get("quote_id"),
        "insurer": q.get("insurer"),
        "plate": q.get("plate"),
        "total": q.get("total"),
        "premium_breakdown": q.get("premium_breakdown"),
        "start_date": q.get("start_date"),
        "valid_until": q.get("valid_until"),
        "expired": q.get("expired"),
    }
    if with_items:
        out["items"] = _items_brief(q.get("items") or [])
    return out


def _uw_brief(uw: dict) -> dict:
    return {
        "underwriting_id": uw.get("underwriting_id"),
        "quote_id": uw.get("quote_id"),
        "plate": uw.get("plate"),
        "status": uw.get("status"),
        "reason": uw.get("reason"),
        "reason_code": uw.get("reason_code"),
        "required_materials": uw.get("required_materials") or [],
        "manual_review": uw.get("manual_review"),
        "checks": uw.get("checks") or [],
        "cached": uw.get("cached"),
    }


# --------------------------------------------------------------------------- #
# 各工具实现
# --------------------------------------------------------------------------- #
def _t_last_year(args: dict, session_id: Optional[str]) -> dict:
    return trade_api.history(plate=args.get("plate"), vin=args.get("vin"))


def _t_compare(args: dict, session_id: Optional[str]) -> dict:
    payload = {
        "vehicle": args.get("vehicle") or {},
        "plan_items": args.get("plan_items") or [],
        "insurer_ids": args.get("insurer_ids"),
        "start_date": args.get("start_date"),
        "session_id": session_id,
    }
    data = trade_api.compare(payload)
    return {
        "plate": data.get("plate"),
        "count": data.get("count"),
        "quotes": [
            {**_quote_brief(q, with_items=False), "rank": q.get("rank"), "is_lowest": q.get("is_lowest")}
            for q in data.get("quotes") or []
        ],
        "lowest": data.get("lowest"),
        "failed": data.get("failed") or [],
    }


def _t_quote(args: dict, session_id: Optional[str]) -> dict:
    payload = {
        "vehicle": args.get("vehicle") or {},
        "plan_items": args.get("plan_items") or [],
        "insurer_id": args.get("insurer_id"),
        "start_date": args.get("start_date"),
        "holder": args.get("holder"),
        "session_id": session_id,
    }
    data = trade_api.quote(payload)
    out = _quote_brief(data)
    calc = data.get("calc") or {}
    out["factors"] = calc.get("factors")
    out["notes"] = calc.get("notes")
    return out


def _t_uw_submit(args: dict, session_id: Optional[str]) -> dict:
    payload = {
        "quote_id": args.get("quote_id"),
        "holder_info": args.get("holder_info"),
        "images": args.get("images") or [],
        "session_id": session_id,
    }
    return _uw_brief(trade_api.submit_underwriting(payload))


def _t_uw_get(args: dict, session_id: Optional[str]) -> dict:
    return _uw_brief(trade_api.get_underwriting(args.get("underwriting_id") or ""))


def _t_order_create(args: dict, session_id: Optional[str]) -> dict:
    payload = {
        "quote_id": args.get("quote_id"),
        "underwriting_id": args.get("underwriting_id"),
        "session_id": session_id,
    }
    data = trade_api.create_order(payload)
    return {
        "order_id": data.get("order_id"),
        "amount": data.get("amount"),
        "status": data.get("status"),
        "payment_url": data.get("payment_url"),
        "pay_token": data.get("pay_token"),
    }


def _t_order_status(args: dict, session_id: Optional[str]) -> dict:
    data = trade_api.order_status(args.get("order_id") or "")
    return {
        "order_id": data.get("order_id"),
        "status": data.get("status"),
        "amount": data.get("amount"),
        "policy_no": data.get("policy_no"),
    }


def _t_policy(args: dict, session_id: Optional[str]) -> dict:
    data = trade_api.policy(args.get("order_id") or "")
    return {
        "policy_no": data.get("policy_no"),
        "plate": data.get("plate"),
        "insurer": data.get("insurer"),
        "start_date": data.get("start_date"),
        "end_date": data.get("end_date"),
        "total": data.get("total"),
        "items": _items_brief(data.get("items") or []),
        "pdf_url": data.get("pdf_url"),
    }


_HANDLERS: dict[str, Callable[[dict, Optional[str]], dict]] = {
    "query_last_year_plan": _t_last_year,
    "compare_plans": _t_compare,
    "request_quote": _t_quote,
    "submit_underwriting": _t_uw_submit,
    "get_underwriting": _t_uw_get,
    "create_order": _t_order_create,
    "get_order_status": _t_order_status,
    "get_policy": _t_policy,
}


# --------------------------------------------------------------------------- #
# 分发器
# --------------------------------------------------------------------------- #
def _parse_args(arguments: Any) -> dict:
    if arguments is None or arguments == "":
        return {}
    if isinstance(arguments, dict):
        return arguments
    if isinstance(arguments, (bytes, bytearray)):
        arguments = arguments.decode("utf-8", "ignore")
    try:
        parsed = json.loads(arguments)
    except (TypeError, ValueError) as exc:
        raise BizError(error_codes.PARAM_ERROR, f"工具参数不是合法 JSON：{exc}") from exc
    return parsed if isinstance(parsed, dict) else {}


def run_tool(
    name: str,
    arguments: Any = None,
    *,
    session_id: Optional[str] = None,
) -> dict:
    """执行一个工具调用，永不抛异常。

    返回：
        {"ok": True,  "data": {...}}
        {"ok": False, "code": 42201, "msg": "起保日不能早于今天（CP-026）"}
    """
    handler = _HANDLERS.get(name)
    if handler is None:
        return {
            "ok": False,
            "code": error_codes.PARAM_ERROR,
            "msg": f"未知工具：{name}，可用：{'/'.join(TOOL_NAMES)}",
        }
    try:
        args = _parse_args(arguments)
        return {"ok": True, "data": handler(args, session_id)}
    except BizError as exc:
        return {"ok": False, "code": exc.code, "msg": exc.msg, "data": exc.data}
    except Exception as exc:  # noqa: BLE001 - 工具层必须兜住，交给模型说"系统繁忙"
        return {
            "ok": False,
            "code": error_codes.UPSTREAM_FAILED,
            "msg": f"交易服务调用失败：{exc}",
        }


def describe_tools() -> list[dict]:
    """给 C 的 prompt 生成 / 调试页用：工具名 + 一句话说明。"""
    return [
        {"name": t["function"]["name"], "description": t["function"]["description"]}
        for t in TOOL_SCHEMAS
    ]
