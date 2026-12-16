"""保单生成（契约 B4 / 21/22 号接口）。

保单 PDF 的渲染器做了三层降级，保证任何环境都能跑：
    1) weasyprint（装了就有高质量排版 PDF，契约指定方案）
    2) reportlab（备选，纯 PDF）
    3) 都没有 -> 回退 HTML（浏览器可直接打印成 PDF，答辩现场不至于开天窗）

detail_json 才是权威数据（A 的保单页按它渲染），PDF 只是"打印件"。
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ...shared import coverage_codes, error_codes, timeutil
from ...shared.base_url import abs_url
from ...shared.db import REPO_ROOT
from ...shared.envelope import BizError
from ...shared.money import D, fmt
from ..models import Insurer, Order, Policy, Quote
from . import base as b

logger = logging.getLogger("app.trade.policy")

CLAUSES = [
    "本保单适用《机动车交通事故责任强制保险条例》及 2020 版商业车险示范条款。",
    "投保人应如实告知车辆使用性质、出险情况，告知不实保险人有权拒赔。",
    "车损险已包含涉水、自燃、盗抢、玻璃单独破碎、无法找到第三方等责任（2020 综改）。",
    "涉水熄火后二次点火造成的发动机损坏不属于保险责任。",
    "新能源车辆适用专属条款，动力电池自然老化、衰减不属于赔付范围。",
    "电子保单与纸质保单具有同等法律效力，可用于年检与交警查验。",
]

INSURER_CODE = {
    "picc": "PICC",
    "pingan": "PAIC",
    "cpic": "CPIC",
    "chinalife": "CLPC",
    "cic": "CIC",
    "ccic": "CCIC",
    "sunshine": "SUNS",
    "tpcx": "TPIC",
    "zhongan": "ZAIC",
    "axa": "AXA",
}


def _policy_no(insurer_id: str, order_id: str) -> str:
    prefix = INSURER_CODE.get(insurer_id, (insurer_id or "BX")[:4].upper())
    stamp = timeutil.now().strftime("%Y%m%d")
    tail = hashlib.sha256(f"{order_id}:{stamp}".encode()).hexdigest()[:6].upper()
    return f"{prefix}{stamp}{tail}"


def _insurer_name(db: Session, insurer_id: str) -> str:
    row = db.get(Insurer, insurer_id)
    return row.name if row else insurer_id


def build_detail(
    db: Session,
    order: Order,
    quote: Quote,
    *,
    paid_at=None,  # noqa: ANN001
) -> dict:
    items = b.quote_items_public(quote.items_json)
    vehicle = json.loads(quote.vehicle_json or "{}")
    holder = json.loads(quote.holder_json or "{}") if quote.holder_json else {}
    insured = json.loads(quote.insured_json or "{}") if quote.insured_json else {}
    req = json.loads(quote.request_json or "{}")
    start_date = req.get("start_date") or timeutil.today_str()
    start_dt = timeutil.parse_dt(start_date) or timeutil.now()
    end_dt = timeutil.end_of_insurance(start_dt)

    total = fmt(D(order.amount_cents) / 100)
    tax = next((i for i in items if i["code"] == "cct"), None)
    premium_items = [i for i in items if i["code"] != "cct"]

    return {
        "policy_no": _policy_no(quote.insurer_id, order.id),
        "order_id": order.id,
        "quote_id": quote.id,
        "status": "issued",
        "issued_at": timeutil.iso(paid_at or timeutil.now()),
        "insurer": {
            "id": quote.insurer_id,
            "name": _insurer_name(db, quote.insurer_id),
        },
        "holder": {
            "name": holder.get("name") or "",
            "id_number": holder.get("id_number") or "",
            "phone": holder.get("phone") or "",
        },
        "insured": {
            "name": insured.get("name") or holder.get("name") or "",
            "id_number": insured.get("id_number") or "",
            "relation": insured.get("relation") or "本人",
        },
        "vehicle": {
            "plate": vehicle.get("plate") or quote.plate,
            "vin": vehicle.get("vin") or "",
            "model": vehicle.get("model") or "",
            "use_nature": vehicle.get("use_nature") or "家庭自用",
            "seat_count": vehicle.get("seat_count") or 5,
            "register_date": vehicle.get("register_date"),
            "is_new_energy": bool(vehicle.get("is_new_energy")),
        },
        "period": {
            "start_at": timeutil.iso(start_dt),
            "end_at": timeutil.iso(end_dt),
            "days": 365,
        },
        "items": [
            {
                "code": i["code"],
                "coverage": i["coverage"],
                "amount": i["amount"],
                "premium": i["premium"],
                "note": i.get("note", ""),
            }
            for i in premium_items
        ],
        "premium": {
            "jqx": next((i["premium"] for i in items if i["code"] == "jqx"), "0.00"),
            "commercial": fmt(sum((D(i["premium"]) for i in premium_items if i["code"] != "jqx"), D(0))),
            "tax": tax["premium"] if tax else "0.00",
            "total": total,
        },
        "payment": {
            "status": "paid",
            "paid_at": timeutil.iso(paid_at or timeutil.now()),
            "channel": "mock",
            "amount": total,
        },
        "clauses": CLAUSES,
        "special_terms": ["本保单为教学演示用模拟保单，不具备真实保险效力。"],
    }


def generate(
    db: Session,
    order: Order,
    quote: Quote,
    *,
    paid_at=None,  # noqa: ANN001
    base_request=None,  # noqa: ANN001
) -> Policy:
    """支付成功后生成保单（幂等：已存在直接返回）。"""
    exists = db.scalars(select(Policy).where(Policy.order_id == order.id)).first()
    if exists:
        return exists

    detail = build_detail(db, order, quote, paid_at=paid_at)
    row = Policy(
        id=b.new_id("pol"),
        order_id=order.id,
        policy_no=detail["policy_no"],
        plate=quote.plate,
        user_id=order.user_id,
        detail_json=b.dump(detail),
        start_at=timeutil.parse_dt(detail["period"]["start_at"]),
        end_at=timeutil.parse_dt(detail["period"]["end_at"]),
    )
    db.add(row)
    db.flush()

    try:
        path = render_pdf_file(row, base_request=base_request)
        if path:
            row.pdf_path = path
            db.flush()
    except Exception as exc:  # noqa: BLE001
        logger.warning("保单 PDF 渲染失败（不影响 JSON 保单）：%s", exc)
    return row


def public(row: Policy, request=None) -> dict:  # noqa: ANN001
    detail = json.loads(row.detail_json)
    detail["pdf_url"] = abs_url(f"/api/policies/{row.order_id}/pdf", request)
    detail["policy_id"] = row.id
    return detail


def get_by_order(db: Session, order_id: str, request=None) -> dict:  # noqa: ANN001
    row = db.scalars(select(Policy).where(Policy.order_id == order_id)).first()
    if row is None:
        raise BizError(error_codes.NOT_FOUND, f"保单未生成（订单可能未支付）：{order_id}")
    return public(row, request)


def list_policies(db: Session, user_id: Optional[str] = None, plate: Optional[str] = None, request=None) -> dict:  # noqa: ANN001
    stmt = select(Policy).order_by(Policy.created_at.desc()).limit(200)
    if user_id:
        stmt = stmt.where(Policy.user_id == user_id)
    if plate:
        stmt = stmt.where(Policy.plate == plate.upper())
    rows = list(db.scalars(stmt))
    items = []
    for r in rows:
        d = json.loads(r.detail_json)
        items.append(
            {
                "policy_id": r.id,
                "policy_no": r.policy_no,
                "order_id": r.order_id,
                "plate": r.plate,
                "insurer": d.get("insurer", {}).get("name"),
                "total": d.get("premium", {}).get("total"),
                "start_at": timeutil.iso(r.start_at),
                "end_at": timeutil.iso(r.end_at),
                "created_at": timeutil.iso(r.created_at),
                "pdf_url": abs_url(f"/api/policies/{r.order_id}/pdf", request),
            }
        )
    return {"items": items, "count": len(items)}


# --------------------------------------------------------------------------- #
# PDF 渲染（三级降级）
# --------------------------------------------------------------------------- #
def render_html(detail: dict) -> str:
    rows_parts = []
    for it in detail["items"]:
        amount_text = "—" if not it.get("amount") else f"{int(it['amount']) / 10000:.0f} 万"
        rows_parts.append(
            "<tr><td>{}</td><td class='num'>{}</td><td class='num'>{}</td></tr>".format(
                it["coverage"], amount_text, it["premium"]
            )
        )
    rows = "".join(rows_parts)
    return f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>机动车保险单 {detail['policy_no']}</title>
<style>
  @page {{ size: A4; margin: 18mm; }}
  body {{ font-family: "Microsoft YaHei","PingFang SC",sans-serif; color:#1a1a1a; font-size:12px; }}
  h1 {{ font-size:20px; text-align:center; margin:0 0 4px; }}
  .sub {{ text-align:center; color:#666; margin-bottom:16px; font-size:11px; }}
  .no {{ text-align:right; font-size:12px; margin-bottom:10px; }}
  table {{ width:100%; border-collapse:collapse; margin:8px 0 14px; }}
  th,td {{ border:1px solid #d0d0d0; padding:6px 8px; text-align:left; }}
  th {{ background:#f5f7fa; font-weight:600; }}
  td.num {{ text-align:right; font-variant-numeric:tabular-nums; }}
  .kv td:first-child {{ width:90px; color:#555; background:#fafafa; }}
  .total {{ font-size:14px; font-weight:700; }}
  .clause {{ color:#555; line-height:1.7; font-size:11px; }}
  .foot {{ margin-top:26px; display:flex; justify-content:space-between; color:#666; font-size:11px; }}
</style></head><body>
<h1>机动车综合商业保险单（电子保单）</h1>
<div class="sub">{detail['insurer']['name']} · 教学演示用模拟保单</div>
<div class="no">保单号：{detail['policy_no']}</div>
<table class="kv">
  <tr><td>投保人</td><td>{detail['holder']['name']}</td><td>被保险人</td><td>{detail['insured']['name']}（{detail['insured']['relation']}）</td></tr>
  <tr><td>车牌号码</td><td>{detail['vehicle']['plate']}</td><td>车架号</td><td>{detail['vehicle']['vin'] or '—'}</td></tr>
  <tr><td>品牌型号</td><td>{detail['vehicle']['model'] or '—'}</td><td>使用性质</td><td>{detail['vehicle']['use_nature']}</td></tr>
  <tr><td>保险期间</td><td colspan="3">{detail['period']['start_at']} 至 {detail['period']['end_at']}</td></tr>
</table>
<table>
  <tr><th>险种</th><th style="width:110px">保额</th><th style="width:110px">保费（元）</th></tr>
  {rows}
  <tr><td colspan="2" class="total">保险费合计（含代收车船税 {detail['premium']['tax']} 元）</td>
      <td class="num total">{detail['premium']['total']}</td></tr>
</table>
<div class="clause"><strong>特别约定</strong><br>{'<br>'.join(detail['special_terms'])}</div>
<div class="clause" style="margin-top:10px"><strong>条款摘要</strong><br>{'<br>'.join(detail['clauses'])}</div>
<div class="foot"><span>出单时间：{detail['issued_at']}</span><span>本保单为模拟数据，仅供教学演示</span></div>
</body></html>"""


def render_pdf_file(row: Policy, base_request=None) -> Optional[str]:  # noqa: ANN001
    """渲染 PDF 到 data/policies/{policy_no}.pdf，返回相对路径；失败返回 None。"""
    detail = json.loads(row.detail_json)
    html = render_html(detail)
    out_dir = Path(REPO_ROOT) / "data" / "policies"
    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / f"{row.policy_no}.pdf"

    try:
        from weasyprint import HTML  # type: ignore

        HTML(string=html).write_pdf(str(pdf_path))
        return f"data/policies/{pdf_path.name}"
    except Exception:  # noqa: BLE001
        pass

    try:
        from reportlab.lib.pagesizes import A4  # type: ignore
        from reportlab.pdfbase import pdfmetrics  # type: ignore
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont  # type: ignore
        from reportlab.pdfgen import canvas  # type: ignore

        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        c = canvas.Canvas(str(pdf_path), pagesize=A4)
        w, h = A4
        y = h - 60
        c.setFont("STSong-Light", 16)
        c.drawString(60, y, f"机动车保险单 {detail['policy_no']}")
        y -= 26
        c.setFont("STSong-Light", 10)
        for line in _flatten(detail):
            if y < 60:
                c.showPage()
                c.setFont("STSong-Light", 10)
                y = h - 60
            c.drawString(60, y, line[:80])
            y -= 16
        c.save()
        return f"data/policies/{pdf_path.name}"
    except Exception:  # noqa: BLE001
        return None


def _flatten(detail: dict) -> list[str]:
    lines = [
        f"保险人：{detail['insurer']['name']}    保单号：{detail['policy_no']}",
        f"投保人：{detail['holder']['name']}    被保险人：{detail['insured']['name']}",
        f"车牌：{detail['vehicle']['plate']}    车架号：{detail['vehicle']['vin'] or '-'}",
        f"期间：{detail['period']['start_at']} ~ {detail['period']['end_at']}",
        "险种明细：",
    ]
    for it in detail["items"]:
        amount = f"{int(it['amount']) / 10000:.0f}万" if it["amount"] else "-"
        lines.append(f"  {it['coverage']}  保额{amount}  保费{it['premium']}元")
    lines.append(f"保费合计：{detail['premium']['total']} 元（含车船税 {detail['premium']['tax']} 元）")
    lines.append("本保单为教学演示用模拟保单，不具备真实保险效力。")
    return lines


def render_pdf_bytes(db: Session, order_id: str) -> tuple[bytes, str]:
    """22 号接口：优先回已落盘的 PDF，没有就现场渲染，最后降级 HTML。"""
    row = db.scalars(select(Policy).where(Policy.order_id == order_id)).first()
    if row is None:
        raise BizError(error_codes.NOT_FOUND, f"保单未生成（订单可能未支付）：{order_id}")
    detail = json.loads(row.detail_json)

    if row.pdf_path:
        path = Path(REPO_ROOT) / row.pdf_path
        if path.exists():
            return path.read_bytes(), f"{row.policy_no}.pdf"

    try:
        from weasyprint import HTML  # type: ignore

        return HTML(string=render_html(detail)).write_pdf(), f"{row.policy_no}.pdf"
    except Exception:  # noqa: BLE001
        pass

    html = render_html(detail)
    return html.encode("utf-8"), f"{row.policy_no}.html"
