"""B 交易核心进程内适配器（整合 B 交付包后重写）。

不再走 HTTP 回环、不再内置 mock：直接调 app.trade.service_api.trade_api（同一进程、
同一套 service 代码、同一事务语义）。对 C 的 tools.py / router_batch 保持旧函数签名与
返回形状（history_policy/quote/quote_compare/underwriting_submit/underwriting_materials/
create_order/pay_order/order_status/get_policy/refresh_quote），WS 契约形状不变。

BizError → ApiError 统一转换（契约 9.1 码值 B/C 共用 error_codes）。
模拟支付页 /api/mock_pay/* 保留：A 的 /pay/:orderId 上线前的演示兜底（MOCK_PAY=0 关闭）。
"""
import html as _html
import json
import logging
import os
from datetime import timedelta

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import HTMLResponse, JSONResponse

from app.shared import db as dbmod
from app.shared.config import settings
from app.shared.envelope import BizError
from app.shared.errors import ApiError
from app.shared.timeutil import end_of_insurance, iso as iso_dt, parse_dt
from app.trade.models import Order
from app.trade.service_api import trade_api

log = logging.getLogger("core.trade_client")

router = APIRouter()

_NAME2ID_FALLBACK = {
    "人保财险": "picc", "人保": "picc", "PICC": "picc",
    "平安财险": "pingan", "平安": "pingan",
    "太保财险": "cpic", "太保": "cpic", "太平洋": "cpic", "太平洋财险": "cpic",
}
_insurer_cache: dict | None = None


def _insurers() -> list[dict]:
    global _insurer_cache
    if _insurer_cache is None:
        try:
            _insurer_cache = {i["id"]: i for i in trade_api.insurers()}
        except Exception as exc:  # noqa: BLE001
            log.warning("insurers() failed: %s", exc)
            _insurer_cache = {}
    return list(_insurer_cache.values())


def insurer_id_of(value) -> str:
    """中文名/简称/id → B 的 insurer_id。"""
    v = str(value or "").strip()
    if not v:
        raise ApiError(40001, "缺少保司")
    ids = {i["id"] for i in _insurers()}
    if v in ids:
        return v
    low = v.lower()
    for i in _insurers():
        if low in (i.get("name") or "").lower() or low in (i.get("short_name") or "").lower():
            return i["id"]
    hit = _NAME2ID_FALLBACK.get(v)
    if hit and hit in ids:
        return hit
    raise ApiError(40001, f"未知保司：{v}")


def insurer_name_of(iid: str) -> str:
    row = _insurer_cache or {}
    return (row.get(iid) or {}).get("name") or iid


def _wrap(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except BizError as e:
        raise ApiError(e.code, e.msg) from e


def _norm_date(v) -> str | None:
    s = str(v or "").strip()
    if not s:
        return None
    if len(s) == 8 and s.isdigit():          # OCR 行驶证：20121127
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _vehicle_payload(vehicle: dict) -> dict:
    v = vehicle or {}
    out = {
        "plate": v.get("plate_number") or v.get("plate") or "",
        "vin": v.get("vin") or None,
        "model": v.get("brand_model") or v.get("model") or None,
        "register_date": _norm_date(v.get("register_date")),
        "use_nature": v.get("use_nature") or "家庭自用",
        "seat_count": int(v.get("seat_count") or 5),
        "engine_no": v.get("engine_no") or None,
    }
    pp = v.get("purchase_price") or v.get("vehicle_value")
    if pp:
        out["purchase_price"] = int(pp)
    if not out["plate"]:
        raise ApiError(40001, "缺少车牌号，无法报价")
    return out


def _person(vehicle: dict, relation: str = "") -> dict | None:
    """B 端 PersonIn：投保人/被保险人透传，保单与核保车主年龄依赖之。"""
    v = vehicle or {}
    name = v.get("id_name") or v.get("owner_name") or ""
    idno = v.get("id_no") or v.get("id_number") or ""
    if not name and not idno:
        return None
    p = {"name": name or None, "id_number": idno or None,
         "phone": v.get("phone") or v.get("mobile") or None}
    if relation:
        p["relation"] = relation
    return p


def _enrich_from_history(vehicle: dict) -> dict:
    """B 车损险需要车型库命中或购置价：缺 model/购置价时用上年保单回填（种子数据含车型与购置价）。"""
    v = dict(vehicle or {})
    if (v.get("brand_model") or v.get("model")) and (v.get("purchase_price") or v.get("vehicle_value")):
        return v
    try:
        hist = trade_api.history(v.get("plate_number") or v.get("plate") or "",
                                 v.get("vin") or "")
    except BizError:
        return v
    ly = (hist or {}).get("last_year") or {}
    if not (v.get("brand_model") or v.get("model")) and ly.get("model"):
        v["brand_model"] = ly["model"]
    if not (v.get("purchase_price") or v.get("vehicle_value")) and ly.get("purchase_price"):
        v["purchase_price"] = ly["purchase_price"]
    if not v.get("register_date") and ly.get("register_date"):
        v["register_date"] = ly["register_date"]
    return v


def _adapt_quote(qp: dict, session_id: str = "") -> dict:
    """B quote_public → C 旧形状（total_premium/factors/insurer 中文名/end_date）。"""
    items = [{"code": i.get("code"), "name": i.get("coverage") or i.get("code"),
              "amount": i.get("amount"), "premium": i.get("premium")}
             for i in (qp.get("items") or [])]
    pb = qp.get("premium_breakdown") or {}
    cf = (qp.get("calc") or {}).get("factors") or {}
    start = (qp.get("calc") or {}).get("start_date") or ""
    start_s = str(start)[:10]
    end_dt = end_of_insurance(start_s) if start_s else None
    return {
        "quote_id": qp.get("quote_id"),
        "session_id": session_id,
        "insurer": (qp.get("insurer") or {}).get("name") or "",
        "insurer_id": (qp.get("insurer") or {}).get("id") or "",
        "items": items,
        "total": qp.get("total"),
        "total_premium": qp.get("total"),
        "commercial_total": pb.get("commercial"),
        "jqx_premium": pb.get("jqx"),
        "vessel_tax": pb.get("tax"),
        "factors": {
            "ncd": cf.get("ncd"),
            "jqx_ncd": cf.get("jqx_ncd"),
            "traffic_violation": cf.get("violation", "1.00"),
            "insurer_pricing": cf.get("own_pricing"),
            "use_nature": cf.get("use_nature"),
            "vehicle_age_years": cf.get("vehicle_age_years"),
        },
        "start_date": start_s,
        "end_date": iso_dt(end_dt)[:10] if end_dt else "",
        "valid_until": qp.get("valid_until") or "",
        "warnings": qp.get("warnings") or [],
        "mock": False,
    }


# --------------------------------------------------------------------------- #
# 旧签名适配层
# --------------------------------------------------------------------------- #
def history_policy(plate: str = "", vin: str = "", request_id=None) -> dict:
    h = _wrap(trade_api.history, plate or None, vin or None)
    ly = h.get("last_year") or {}
    lapse = h.get("lapse") or {}
    found = bool(h.get("found"))
    items = ly.get("items") or []
    szx = next((i.get("amount") for i in items if i.get("code") == "szx"), None)
    ncd_raw = ly.get("ncd")
    try:
        ncd = float(ncd_raw) / 100 if ncd_raw and float(ncd_raw) > 3 else float(ncd_raw or 1.0)
    except (TypeError, ValueError):
        ncd = 1.0
    return {
        "has_history": found,
        "plate_number": (h.get("plate") or plate or ""),
        "insurer": (ly.get("insurer") or {}).get("name") if isinstance(ly.get("insurer"), dict) else ly.get("insurer"),
        "insurer_id": (ly.get("insurer") or {}).get("id") if isinstance(ly.get("insurer"), dict) else ly.get("insurer"),
        "policy_no": ly.get("policy_no"),
        "claims": ly.get("claims", 0),
        "ncd": ncd if found else None,
        "ncd_text": h.get("ncd_text"),
        "coverages": [i.get("code") for i in items],
        "szx_amount": szx,
        "expiry_date": ly.get("expired_date"),
        "lapsed_days": lapse.get("gap_days"),
        "need_inspection": bool(lapse.get("needs_inspection")),
        "model": ly.get("model"),
        "purchase_price": ly.get("purchase_price"),
        "register_date": _norm_date(ly.get("register_date")),
        "use_nature": ly.get("use_nature"),
        "suggestion": h.get("suggestion"),
        "raw": h,
    }


def quote(session_id, vehicle, coverages, insurer, ncd=1.0, start_date="",
          actor="llm", request_id=None) -> dict:
    payload = {
        "vehicle": _vehicle_payload(_enrich_from_history(vehicle)),
        "plan_items": [{"code": c.get("code"), "amount": c.get("amount")} for c in (coverages or [])],
        "insurer_id": insurer_id_of(insurer),
        "start_date": start_date,
        "session_id": session_id,
        "request_id": request_id,
    }
    _p = _person(vehicle)
    if _p:
        payload["owner"] = _p
        payload["holder"] = _p
        payload["insured"] = {**_p, "relation": "本人"}
    qp = _wrap(trade_api.quote, payload, request_id)
    return _adapt_quote(qp, session_id)


def quote_compare(session_id, vehicle, coverages, ncd=1.0, start_date="",
                  insurers=None, actor="llm", request_id=None) -> list[dict]:
    payload = {
        "vehicle": _vehicle_payload(_enrich_from_history(vehicle)),
        "plan_items": [{"code": c.get("code"), "amount": c.get("amount")} for c in (coverages or [])],
        "start_date": start_date,
        "session_id": session_id,
        "request_id": request_id,
    }
    _p = _person(vehicle)
    if _p:
        payload["owner"] = _p
        payload["holder"] = _p
        payload["insured"] = {**_p, "relation": "本人"}
    if insurers:
        payload["insurer_ids"] = [insurer_id_of(i) for i in insurers]
    res = _wrap(trade_api.compare, payload, request_id)
    return [_adapt_quote(q, session_id) for q in (res.get("quotes") or [])]


def _uw_map(uw: dict) -> dict:
    status = uw.get("status")
    mapped = {"pass": "pass", "need_inspection": "need_material", "fail": "reject"}.get(status, status)
    req = uw.get("required_materials") or []
    return {
        "uw_id": uw.get("underwriting_id"),
        "underwriting_id": uw.get("underwriting_id"),
        "quote_id": uw.get("quote_id"),
        "status": mapped,
        "reason": uw.get("reason") or "",
        "message": uw.get("reason") or "",
        "need_materials": [m.get("name") or m.get("code") for m in req],
        "checks": uw.get("checks") or [],
        "manual_review": bool(uw.get("manual_review")),
    }


def underwriting_submit(session_id, quote_id, vehicle=None, actor="llm", request_id=None) -> dict:
    uw = _wrap(trade_api.submit_underwriting,
               {"quote_id": quote_id, "session_id": session_id, "images": [],
                "request_id": request_id}, request_id)
    return _uw_map(uw)


def underwriting_materials(uw_id, file_ids, session_id="", actor="user", request_id=None) -> dict:
    uw = _wrap(trade_api.add_materials, uw_id, list(file_ids or []), None)
    return _uw_map(uw)


def create_order(session_id, quote_id, actor="llm", request_id=None) -> dict:
    o = _wrap(trade_api.create_order,
              {"quote_id": quote_id, "session_id": session_id, "request_id": request_id},
              request_id)
    o["expires_in"] = 900
    return o


def pay_order(order_id, session_id="", actor="user", request_id=None) -> dict:
    p = _wrap(trade_api.pay, order_id)
    if os.getenv("MOCK_PAY", "1") == "1":
        # A 的 /pay/:orderId 上线前的演示兜底：指向 C 的模拟支付页
        p["payment_url"] = settings.public_url(f"/api/mock_pay/{order_id}")
    p.setdefault("expires_in", 900)
    return p


def order_status(order_id, request_id=None) -> dict:
    st = _wrap(trade_api.order_status, order_id)
    st.setdefault("channel", "third_party")
    return st


def get_policy(order_id, session_id="", request_id=None) -> dict:
    pol = _wrap(trade_api.policy, order_id)
    period = pol.get("period") or {}
    premium = pol.get("premium") or {}
    return {
        "policy_no": pol.get("policy_no"),
        "order_id": order_id,
        "insurer": (pol.get("insurer") or {}).get("name") or "",
        "items": [{"code": i.get("code"), "name": i.get("coverage") or i.get("code"),
                   "amount": i.get("amount"), "premium": i.get("premium")}
                  for i in (pol.get("items") or [])],
        "total_premium": premium.get("total"),
        "total": premium.get("total"),
        "premium_breakdown": premium,
        "start_date": (period.get("start_at") or "")[:10],
        "end_date": (period.get("end_at") or "")[:10],
        "pdf_url": pol.get("pdf_url"),
        "holder": pol.get("holder"),
        "insured": pol.get("insured"),
        "vehicle": pol.get("vehicle"),
        "mock": False,
    }


def refresh_quote(quote_id, session_id="", actor="user", request_id=None) -> dict:
    qp = _wrap(trade_api.refresh_quote, quote_id, request_id)
    return _adapt_quote(qp, session_id)


# --------------------------------------------------------------------------- #
# 模拟第三方支付页（演示兜底；A 的 /pay/:orderId 就绪后设 MOCK_PAY=0）
# --------------------------------------------------------------------------- #
def _order_row(order_id: str):
    with dbmod.session_scope() as db:
        row = db.get(Order, order_id)
        if row is None:
            return None
        return {"order_id": row.id, "status": row.status, "pay_token": row.pay_token,
                "amount": row.amount_cents, "plate": row.plate}


@router.get("/mock_pay/{order_id}", include_in_schema=False)
def mock_pay_page(order_id: str):
    row = _order_row(order_id)
    if row is None:
        return JSONResponse(status_code=404, content={"code": 40401, "msg": "订单不存在", "data": None})
    amount = f"{row['amount'] / 100:.2f}"
    disabled = "disabled" if row["status"] == "paid" else ""
    label = "已支付" if row["status"] == "paid" else "确认支付"
    html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>模拟收银台 {row['order_id']}</title>
<style>body{{font-family:"Microsoft YaHei",sans-serif;background:#f2f4f7;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}}
.card{{background:#fff;border-radius:12px;padding:32px 40px;box-shadow:0 6px 24px rgba(0,0,0,.08);text-align:center;min-width:320px}}
.amt{{font-size:34px;font-weight:700;margin:12px 0}} button{{margin-top:18px;width:100%;padding:12px;border:0;border-radius:8px;background:#1677ff;color:#fff;font-size:16px;cursor:pointer}}
button:disabled{{background:#bbb}} .muted{{color:#888;font-size:12px;margin-top:14px}}</style></head>
<body><div class="card"><div>车险订单 · {_html.escape(str(row['plate'] or ''))}</div>
<div class="amt">¥ {amount}</div>
<div class="muted">订单号 {row['order_id']}（教学演示模拟支付）</div>
<button id="pay" {disabled} onclick='pay()'>{label}</button>
<div class="muted" id="msg"></div>
<script>async function pay(){{const b=document.getElementById('pay');b.disabled=true;b.textContent='支付中…';
const r=await fetch('/api/mock_pay/{row['order_id']}/confirm',{{method:'POST',headers:{{'Content-Type':'application/json'}},body:JSON.stringify({{token:'{row['pay_token']}'}})}});
const j=await r.json();
document.getElementById('msg').textContent=j&&j.code===0?'支付成功，请回到对话窗口告知智能体':'支付失败：'+(j&&j.msg||r.status);
if(j&&j.code===0){{b.textContent='已支付';}}else{{b.disabled=false;b.textContent='确认支付';}}}}</script>
</div></body></html>"""
    return HTMLResponse(html)


@router.post("/mock_pay/{order_id}/confirm", include_in_schema=False)
def mock_pay_confirm(order_id: str, payload: dict = Body(default=None)):
    if not isinstance(payload, dict):   # 兼容进程内直调（FastAPI Body 标记/None）
        payload = {}
    row = _order_row(order_id)
    if row is None:
        return JSONResponse(status_code=404, content={"code": 40401, "msg": "订单不存在", "data": None})
    if row["status"] == "paid":
        return {"code": 0, "msg": "ok", "data": {"order_id": order_id, "status": "paid", "idempotent": True}}
    if not payload.get("token") or payload.get("token") != row["pay_token"]:
        return JSONResponse(status_code=403, content={"code": 40301, "msg": "支付令牌无效", "data": None})
    try:
        res = trade_api.payment_callback(
            {"order_id": order_id, "status": "success", "token": row["pay_token"], "channel": "mock"})
    except BizError as e:
        return JSONResponse(status_code=e.http_status, content={"code": e.code, "msg": e.msg, "data": None})
    return {"code": 0, "msg": "ok", "data": res}
