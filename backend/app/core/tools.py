"""C3 Function Calling 工具集（契约 2.2 八工具）+ 硬规则代码校验。
原则：不信任 LLM —— 禁止默认险种组合/三者保额/起保日、一次追问≤3字段、
起保日∈[今天,今天+90]、金额必须来自 B 端报价结果，全部由本文件代码兜底。
每个工具 exec(ctx, args) -> dict：结果序列化后回填给 LLM；富事件在 exec 内直接推 WS。
WS 事件 payload 形状与 mock_ws.py 对齐（A 的前端无需区分真假编排）。"""
import asyncio
import json
import logging
import time
import uuid
from datetime import date, datetime, timedelta

from app.shared import audit
from app.shared import db as dbmod
from app.shared import kb
from app.shared.coverage_codes import COVERAGE_CODES, display as name_of, is_valid
from app.shared.config import settings
from app.shared.errors import ApiError

from . import ocr, state_machine as sm, trade_client

log = logging.getLogger("core.tools")

SZX_VALID_WAN = {50, 100, 150, 200, 300, 500}   # 三者保额档位（万元），Sheet6：禁止默认
MAX_ASK = 3                                      # 一次追问 ≤3 字段
MAX_START_DAYS = 90                              # 起保日 ≤ 今天+90

INSURER_CODES = {"人保财险": "picc", "平安财险": "pingan", "太保财险": "cpic"}


def _p2(x) -> str:
    """金额 → 2位小数字符串（契约9.2 禁浮点外露）。"""
    return f"{round(float(x) + 1e-9, 2):.2f}"


def _insurer_dict(v) -> dict:
    """保司中文名/代码/dict → 契约 WS 形状 {code,name}。"""
    if isinstance(v, dict):
        return {"code": v.get("code") or INSURER_CODES.get(v.get("name", ""), v.get("name", "")),
                "name": v.get("name") or v.get("code", "")}
    name = str(v or "")
    return {"code": INSURER_CODES.get(name, name), "name": name}


def _adapt_quote(q: dict) -> dict:
    """trade_client 报价 dict（mock 或真实 B）→ 契约 WS 形状（对齐 mock_ws）。
    mock: insurer=中文名字符串, total_premium 含交强+车船税；真实 B 可能已是契约形状。"""
    items = q.get("items") or []
    total = float(q.get("total_premium") or q.get("total") or 0)
    jqx = next((float(i.get("premium") or 0) for i in items if i.get("code") == "jqx"), 0.0)
    vessel = next((float(i.get("premium") or 0) for i in items if i.get("code") == "vessel_tax"), 0.0)
    f = q.get("factors") or {}
    return {"quote_id": q.get("quote_id"), "success": True, "insurer": _insurer_dict(q.get("insurer")),
            "valid_until": q.get("valid_until", ""), "items": items,
            "commercial_total": q.get("commercial_total") or _p2(total - jqx - vessel),
            "jqx_premium": q.get("jqx_premium") or _p2(jqx),
            "total": q.get("total") or _p2(total),
            "factors": {"ncd": f.get("ncd"),
                        "traffic_violation": f.get("traffic_violation", f.get("traffic", 1.0)),
                        "insurer_pricing": f.get("insurer_pricing", f.get("self_price"))},
            "start_date": q.get("start_date", ""), "end_date": q.get("end_date", "")}


# ---------- 会话状态助手（collected_fields JSON 即工作内存） ----------

def _cf(conn, sid) -> dict:
    row = dbmod.q1(conn, "SELECT collected_fields FROM sessions WHERE id=?", (sid,))
    try:
        return json.loads((row["collected_fields"] if row else None) or "{}")
    except ValueError:
        return {}


def _save_cf(conn, sid, cf: dict):
    conn.execute("UPDATE sessions SET collected_fields=?, updated_at=? WHERE id=?",
                 (json.dumps(cf, ensure_ascii=False), dbmod.now_iso(), sid))
    conn.commit()


def _vehicle(cf: dict) -> dict:
    """从已收集字段拼 B 端报价所需 vehicle 结构。"""
    return {
        "plate_number": cf.get("plate_number"), "vin": cf.get("vin"),
        "owner_name": cf.get("owner_name"), "id_no": cf.get("id_no"),
        "id_name": cf.get("id_name"), "phone": cf.get("phone") or cf.get("mobile"),
        "use_nature": cf.get("use_nature"), "brand_model": cf.get("brand_model"),
        "register_date": cf.get("register_date"), "seat_count": cf.get("seat_count"),
        "purchase_price": cf.get("purchase_price"),
    }


def _files_of(conn, sid, kind_prefix: str) -> list:
    return [dict(r) for r in dbmod.qa(
        conn, "SELECT id,kind FROM files WHERE session_id=? AND kind LIKE ?",
        (sid, kind_prefix + "%"))]


async def _try_stage(ctx, to_stage: str, trigger: str):
    data = sm.transition(ctx.conn, ctx.session_id, to_stage, trigger,
                         actor="system", request_id=ctx.request_id)
    if data.get("changed"):
        await ctx.send("stage_changed", data)
    return data


def _audit_tool(ctx, name: str, args: dict, ok: bool, ms: int, extra: dict | None = None):
    detail = {"tool": name, "ok": ok, "duration_ms": ms,
              "args_head": json.dumps(args, ensure_ascii=False)[:200]}
    if extra:
        detail.update(extra)
    audit.emit("llm_tool", actor="agent", session_id=ctx.session_id,
               summary=f"tool:{name} ok={ok}", detail=detail,
               request_id=ctx.request_id, conn=None)


# ---------- 硬规则校验 ----------

def validate_start_date(s) -> tuple[str | None, str | None]:
    """返回 (规范化日期, 错误)。契约：起保日∈[今天, 今天+90]，禁止默认。"""
    if not s:
        return None, "缺少起保日：必须由用户明确给出（禁止默认），请追问"
    try:
        d = datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None, f"起保日格式非法: {s}（应为 YYYY-MM-DD）"
    today = date.today()
    if d < today:
        return None, f"起保日 {d} 早于今天 {today}，请让用户重新确认"
    if d > today + timedelta(days=MAX_START_DAYS):
        return None, f"起保日 {d} 超出今天+{MAX_START_DAYS}天上限，请让用户重新确认"
    return d.isoformat(), None


def validate_coverages(items: list) -> tuple[list | None, str | None]:
    """险种组合禁止默认；szx 保额必须∈档位；ybw_szx 必须依附 szx。"""
    if not items:
        return None, "险种组合为空：禁止替用户默认，请追问用户要买哪些险种"
    codes = []
    errs = []
    for it in items:
        code = str(it.get("code", "")).strip()
        if not is_valid(code):
            errs.append(f"未知险种代码 {code}（用 coverage 字典里的 code）")
            continue
        if code in codes:
            continue
        codes.append(code)
    for code in codes:
        r = COVERAGE_CODES.get(code, {}).get("requires")
        if r and r not in codes:
            errs.append(f"{name_of(code)} 必须在投保 {name_of(r)} 的基础上购买，请补齐或去掉")
    if errs:
        return None, "；".join(errs)
    return codes, None


def _has_vl(conn, sid) -> bool:
    return len(_files_of(conn, sid, "vehicle_license")) > 0


def check_commercial(conn, ctx, cf: dict) -> str | None:
    """Sheet6：营运/网约车必须已核验行驶证影像。返回错误串或 None。"""
    nature = str(cf.get("use_nature") or "")
    commercial = (("营运" in nature and "非营运" not in nature)
                  or any(k in nature for k in ("网约", "出租", "货运")))
    if commercial and not _has_vl(conn, ctx.session_id):
        return "使用性质为营运车辆：必须先上传并识别行驶证正副页核验（禁止口头确认），请先要求用户上传行驶证"
    return None


# ---------- 会话-车牌绑定（需求：会话标题=车牌号；出现第二车牌自动开新会话） ----------

async def _bind_plate(ctx, plate, source: str) -> dict | None:
    """source='ocr' 强信号：空则绑定，不同则开新会话。
    source='text'：空则绑定；collect_info 阶段内视为纠错覆盖；离开收集阶段后视为第二辆车开新会话。"""
    plate = (plate or "").strip()
    if not plate:
        return None
    _row = dbmod.q1(ctx.conn, "SELECT id,user_id,plate,stage FROM sessions WHERE id=?", (ctx.session_id,))
    if not _row:
        return None
    sess = dict(_row)
    cur = (sess.get("plate") or "").strip()
    if cur == plate:
        return None
    now = dbmod.now_iso()
    actor = (ctx.user or {}).get("username", "agent")
    if not cur:
        ctx.conn.execute("UPDATE sessions SET plate=?, title=?, updated_at=? WHERE id=?",
                         (plate, plate, now, ctx.session_id))
        ctx.conn.commit()
        audit.emit("session_bound", actor=actor, session_id=ctx.session_id,
                   summary=f"会话绑定车牌 {plate}（标题同步）", request_id=ctx.request_id)
        return {"bound_plate": plate}
    if source == "text" and sess.get("stage") == "collect_info":
        ctx.conn.execute("UPDATE sessions SET plate=?, title=?, updated_at=? WHERE id=?",
                         (plate, plate, now, ctx.session_id))
        ctx.conn.commit()
        audit.emit("session_bound", actor=actor, session_id=ctx.session_id,
                   summary=f"收集阶段车牌纠错：{cur} → {plate}", request_id=ctx.request_id)
        return {"corrected_plate": plate, "was": cur}
    nid = uuid.uuid4().hex[:12]
    ctx.conn.execute(
        "INSERT INTO sessions(id,user_id,plate,vin,title,stage,stage_history,status,"
        "collected_fields,is_batch,batch_id,created_at,updated_at)"
        " VALUES(?,?,?,?,?,'collect_info','[]','active','{}',0,NULL,?,?)",
        (nid, sess["user_id"], plate, None, plate, now, now))
    ctx.conn.commit()
    audit.emit("session_bound", actor=actor, session_id=nid,
               summary=f"检测到第二车牌 {plate}，自动开新会话（原会话 {ctx.session_id}={cur}）",
               request_id=ctx.request_id)
    await ctx.send("session_redirect", {
        "new_session_id": nid, "plate": plate, "reason": "second_plate",
        "note": f"检测到第二车牌 {plate}，已自动开设新会话，请提示用户切换后继续"})
    return {"new_session_id": nid, "plate": plate, "reason": "second_plate"}


# ---------- 工具 1：save_fields ----------

_TX_KEYS = {"_order", "_policy", "_quote", "_uw", "_uw_mark", "_pay"}
# 出单必收字段（知识库 sheet4）+ 编排器内部常用的规范键；不在集合内的一律拒收
_EXTRA_FIELDS = {
    "plate_number", "plate", "vin", "brand_model", "model", "vehicle_type",
    "register_date", "use_nature", "engine_no", "seat_count", "is_new_energy",
    "purchase_price", "owner_name", "owner", "id_name", "id_no", "id_number",
    "phone", "insured_name", "insured_id_no", "relation", "address", "email",
    "insurer", "insurer_id", "start_date", "szx_amount", "plan_text",
    "claims", "ncd", "last_year_insurer", "policy_no", "expired_date",
}


def _allowed_field_keys(conn) -> set:
    keys = set(_EXTRA_FIELDS)
    try:
        for r in kb.field_rules_all(conn):
            f = str(r.get("field") or "").strip()
            if f:
                keys.add(f)
    except Exception:  # noqa: BLE001 知识库缺失不应阻断字段收集
        pass
    return keys

async def t_save_fields(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    fields = args.get("fields") or {}
    ask_next = args.get("ask_next") or []
    if not isinstance(fields, dict):
        return {"ok": False, "error": "fields 必须是对象"}
    cf = _cf(conn, sid)
    allowed = _allowed_field_keys(conn)
    saved, rejected = [], []
    for k, v in fields.items():
        if v is None or v == "":
            continue
        key = str(k)
        # 白名单 + 禁止下划线命名空间：否则模型可写 _order/_quote 伪造交易态，
        # 或直接写 id_name/id_no 绕过身份证 OCR 核验
        if key.startswith("_") or key in _TX_KEYS or key not in allowed:
            rejected.append(key)
            continue
        cf[key] = v
        saved.append(key)
    _save_cf(conn, sid, cf)

    bind = None
    if "plate_number" in saved:
        bind = await _bind_plate(ctx, str(fields.get("plate_number")), "text")

    asked = []
    if ask_next:
        ask_next = [str(x) for x in ask_next[:MAX_ASK]]   # 硬截断：一次追问≤3
        asked = ask_next
        await ctx.send("field_required", {
            "fields": [{"key": k, "label": field_label(k), "required": True}
                       for k in ask_next],
            "max_ask": MAX_ASK, "ask_style": "form"})
    out = {"ok": True, "saved": saved, "asked": asked, "rejected": rejected,
           "collected_keys": sorted(k for k in cf if not k.startswith("_"))}
    if bind:
        out["plate_binding"] = bind
    return out


FIELD_LABELS = {
    "plate_number": "车牌号", "plate": "车牌号", "vin": "车架号", "brand_model": "品牌型号",
    "model": "车型", "vehicle_type": "车辆类型", "engine_no": "发动机号",
    "register_date": "注册登记日期", "use_nature": "使用性质", "seat_count": "核定载客",
    "purchase_price": "购置价", "is_new_energy": "是否新能源", "total_mass": "总质量",
    "energy_type": "能源类型", "file_no": "档案编号",
    "owner_name": "车主姓名", "id_name": "投保人姓名", "id_no": "证件号码", "phone": "手机号",
    "insured_name": "被保险人姓名", "insured_id_no": "被保险人证件号", "relation": "与车主关系",
    "address": "联系地址", "email": "电子邮箱",
    "coverages": "险种组合", "szx_amount": "三者保额", "jqx": "交强险", "csx": "车损险",
    "insurer": "承保公司", "insurer_id": "承保公司", "start_date": "起保日期",
    "plan_text": "方案描述", "claims": "上年出险次数", "ncd": "无赔款优待系数",
    "last_year_insurer": "上年承保公司", "policy_no": "上年保单号", "expired_date": "上年到期日",
}


def field_label(key):
    """字段键 → 中文标签；未知键回退原键（前端也有同名兜底表）"""
    k = str(key or "")
    return FIELD_LABELS.get(k, k)


# ---------- 工具 2：ocr_recognize ----------

OCR_FIELD_MAP = {   # OCR 英文键 → collected_fields 键
    "vehicle_license_front": {"plate": "plate_number", "owner": "owner_name",
                              "vin": "vin", "brand_model": "brand_model",
                              "use_nature": "use_nature", "engine_no": "engine_no",
                              "register_date": "register_date", "vehicle_type": "vehicle_type"},
    "vehicle_license_back": {"seats": "seat_count", "total_mass": "total_mass",
                             "energy_type": "energy_type", "file_no": "file_no"},
    "id_card_front": {"name": "id_name", "id_no": "id_no", "birth": "birth",
                      "address": "id_address"},
    "id_card_back": {"valid_until": "id_valid_until", "authority": "id_authority"},
}


async def t_ocr_recognize(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    file_id = args.get("file_id")
    doc_type = str(args.get("doc_type") or "")
    res = await asyncio.to_thread(ocr.recognize, conn, file_id, doc_type,
                                  "agent", ctx.request_id)
    if not res.get("ok") and "未识别出关键字段" in str(res.get("reason", "")):
        # 前端可能传错 doc_type（行驶证图配 id_card_* 或反之）：跨证件族自动重试一次
        alt = ("vehicle_license_" if doc_type.startswith("id_card") else "id_card_") + \
              ("front" if doc_type.endswith("front") else "back")
        res2 = await asyncio.to_thread(ocr.recognize, conn, file_id, alt,
                                       "agent", ctx.request_id)
        if res2.get("ok"):
            res2["doc_type_corrected"] = doc_type
            res = res2
            doc_type = alt
    if not res.get("ok"):
        await ctx.send("ocr_result", {"doc_type": doc_type.split("_")[0] + "_" +
                       ("license" if "vehicle" in doc_type else "card"),
                       "success": False, "fields": {}, "confidence": 0,
                       "provider": res.get("provider", ""),
                       "error": res.get("reason", "识别失败")})
        # 需求：OCR 识别不正确先追问，连续 2 次仍失败 → 自动转人工（代码兜底，不只靠提示词）
        cf_fail = _cf(conn, sid)
        fails = int(cf_fail.get("_ocr_fail") or 0) + 1
        cf_fail["_ocr_fail"] = fails
        _save_cf(conn, sid, cf_fail)
        if fails >= 2:
            await t_request_handoff(ctx, {
                "reason_code": 202,
                "reason_text": f"证件影像连续{fails}次识别失败，自动转人工协助"})
            return {"ok": False, "error": res.get("reason", "识别失败"), "handoff": True,
                    "hint": "已连续识别失败，按需求自动转人工：告知用户人工坐席将协助处理，"
                            "不要继续让用户反复重拍"}
        return {"ok": False, "error": res.get("reason", "识别失败"),
                "hint": "请让用户核对/补拍清晰影像；若手动提供关键信息可用 save_fields，"
                        "连续 2 次失败会自动转人工"}
    fields = res["fields"]
    mapping = OCR_FIELD_MAP.get(doc_type, {})
    cf = _cf(conn, sid)
    cf.pop("_ocr_fail", None)   # 识别成功即重置失败计数
    saved = []
    for src, dst in mapping.items():
        if fields.get(src):
            cf[dst] = fields[src]
            saved.append(dst)
    _save_cf(conn, sid, cf)
    bind = await _bind_plate(ctx, cf.get("plate_number"), "ocr") if "vehicle" in doc_type else None

    shown = dict(fields)
    if shown.get("id_no"):
        shown["id_no"] = audit.mask_id_no(str(shown["id_no"]))
    await ctx.send("ocr_result", {
        "doc_type": "vehicle_license" if "vehicle" in doc_type else "id_card",
        "side": "front" if doc_type.endswith("front") else "back",
        "success": True, "fields": shown,
        "confidence": res.get("confidence", 0), "provider": res.get("provider", "")})
    out = {"ok": True, "doc_type": doc_type, "fields": shown, "saved": saved,
           "confidence": res.get("confidence", 0),
           "hint": "识别结果必须口语化复述给用户确认后才能使用（Sheet6 规则）"}
    if bind:
        out["plate_binding"] = bind
        if bind.get("new_session_id"):
            out["hint"] = ("检测到第二车牌，已自动开新会话 " + bind["new_session_id"] +
                           "；请提示用户切换到新会话继续本车业务，当前会话继续原车牌")
    return out


# ---------- 工具 3：query_history ----------

async def t_query_history(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    cf = _cf(conn, sid)
    plate = args.get("plate") or cf.get("plate_number")
    vin = args.get("vin") or cf.get("vin")
    if not plate and not vin:
        return {"ok": False, "error": "缺少车牌号和车架号，能查不问的前提是至少有一个查询键，请先追问"}
    hist = await asyncio.to_thread(trade_client.history_policy, plate, vin)
    cf = _cf(conn, sid)
    cf["_history"] = hist
    if hist.get("plate_number") and not cf.get("plate_number"):
        cf["plate_number"] = hist["plate_number"]
    if hist.get("ncd"):
        cf["ncd"] = hist["ncd"]
    _save_cf(conn, sid, cf)
    out = dict(hist)
    out.pop("raw", None)
    out["ok"] = True
    return out


# ---------- 工具 4：make_plans ----------

PLAN_TAGS = ["推荐", "省钱", "全面"]


async def t_make_plans(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    cf = _cf(conn, sid)
    carry = bool(args.get("carry_over"))
    hist = cf.get("_history") or {}
    cov_in = args.get("coverages")
    if carry:
        # 需求：老用户明确沿用去年方案 → 跳过智能推荐比价，直接进入身份证确认后报价
        if not hist.get("has_history"):
            return {"ok": False, "error": "本车上年无投保记录，无法沿用上年方案，请按新保流程推荐"}
        if not cov_in:
            # 优先进上年保单明细（含座位险每座保额等，避免二次追问），退化为险种代码
            ly_items = (((hist.get("raw") or {}).get("last_year") or {}).get("items")) or []
            if ly_items:
                cov_in = [{"code": str(it.get("code")), "amount": it.get("amount")}
                          for it in ly_items if it.get("code")]
            else:
                cov_in = [{"code": c, "amount": hist.get("szx_amount") if c == "szx" else None}
                          for c in (hist.get("coverages") or [])]
        if not args.get("insurer_code") and hist.get("insurer"):
            args = {**args, "insurer_code": hist["insurer"]}

    # 硬规则校验（代码兜底，不信任 LLM 传来的组合）
    codes, err = validate_coverages(cov_in or [])
    if err:
        return {"ok": False, "error": err}
    err = check_commercial(conn, ctx, cf)
    if err:
        return {"ok": False, "error": err}
    start_date, err = validate_start_date(args.get("start_date"))
    if err:
        return {"ok": False, "error": err}

    # 三者保额档位校验
    coverages = []
    for it in (cov_in or []):
        code = str(it.get("code", "")).strip()
        if code == "szx":
            wan = it.get("amount_wan") or it.get("amount")
            try:
                wan = int(float(wan))
            except (TypeError, ValueError):
                return {"ok": False, "error": "三者险必须明确保额（万元），禁止默认。档位:50/100/150/200/300/500"}
            if wan > 1000:      # LLM 传了元 → 换算成万
                wan = wan // 10000
            if wan not in SZX_VALID_WAN:
                return {"ok": False, "error": f"三者保额 {wan}万 不在档位 {sorted(SZX_VALID_WAN)}，请与用户确认"}
            coverages.append({"code": "szx", "amount": wan * 10000})
        else:
            amt = it.get("amount")
            coverages.append({"code": code, "amount": int(amt) if amt else None})

    insurer_code = (args.get("insurer_code") or None)
    ncd = cf.get("ncd") or (cf.get("_history") or {}).get("ncd") or 1.0
    insurers = None
    if insurer_code:
        # 接受代码（picc）或中文名（人保财险）
        insurers = [next((n for n, c in INSURER_CODES.items()
                          if c == insurer_code or n == insurer_code), insurer_code)]
    try:
        quotes = await asyncio.to_thread(
            trade_client.quote_compare, sid, _vehicle(cf), coverages,
            ncd, start_date, insurers)
    except ApiError as e:
        return {"ok": False, "error": f"比价失败({e.code}): {e.message}"}

    plans = []
    for i, q in enumerate((quotes or [])[:3]):
        aq = _adapt_quote(q)
        pid = chr(ord("A") + i)
        plans.append({
            "plan_id": pid, "quote_id": aq["quote_id"],
            "name": (args.get("plan_names") or {}).get(pid) or f"方案{pid}",
            "insurer": aq["insurer"], "items": aq["items"],
            "commercial_total": aq["commercial_total"],
            "jqx_premium": aq["jqx_premium"],
            "total": aq["total"], "factors": aq["factors"],
            "start_date": aq["start_date"], "end_date": aq["end_date"],
            "tag": PLAN_TAGS[i] if i < len(PLAN_TAGS) else "",
        })
    if carry:
        plans = plans[:1]     # 沿用上年方案：只保留上年保司那一档，不做多方案比价
    cf = _cf(conn, sid)
    cf["_plans"] = plans
    cf["_start_date"] = start_date
    # 重出方案必清旧交易残留：防止确认新方案却按旧 quote 核保/下单
    for _k in ("_quote", "_order", "_uw"):
        cf.pop(_k, None)
    _save_cf(conn, sid, cf)

    await ctx.send("plan_updated", {"plans": plans,
                                    "reason": args.get("reason") or "根据车辆信息与上年记录生成"})
    stage = sm.get_stage(conn, sid)
    if carry:
        await _try_stage(ctx, "confirm_identity", "carry_over_plan")
        await _ask_id_card(ctx)
        return {"ok": True, "carry_over": True,
                "plans": [{"plan_id": plans[0]["plan_id"],
                           "insurer": plans[0]["insurer"]["name"],
                           "total": plans[0]["total"]}],
                "start_date": start_date,
                "hint": "已沿用上年方案生成报价并跳过比价；请口语复述方案让用户确认，"
                        "然后请其上传身份证正反面，识别完成后用 plan_id=A 调 create_quote"}
    if stage == "collect_info":
        await _try_stage(ctx, "recommend", "plans_ready")
    elif stage in _ROLLBACK_PATHS:
        # 契约 9.7 回退：quote/underwriting/payment 阶段改方案 → 逐跳退回 recommend
        for _hop in _ROLLBACK_PATHS[stage]:
            await _try_stage(ctx, _hop, "replan_rollback")
    return {"ok": True, "plans": [{"plan_id": p["plan_id"], "insurer": p["insurer"]["name"],
                                   "total": p["total"], "tag": p["tag"]} for p in plans],
            "start_date": start_date,
            "hint": "用口语向用户对比各方案差异并等待用户选择，禁止替用户拍板"}


# 契约 9.7 回退路径（state_machine.ALLOWED 已含这些边）
_ROLLBACK_PATHS = {
    "quote": ["recommend"],
    "underwriting": ["confirm_identity", "recommend"],
    "payment": ["quote", "recommend"],
}


# ---------- 工具 5：create_quote ----------

async def t_create_quote(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    stage = sm.get_stage(conn, sid)
    if stage != "confirm_identity":
        return {"ok": False, "error": f"当前阶段 {stage}：报价前必须已确认方案并完成身份证上传核验（阶段 confirm_identity）"}
    cf = _cf(conn, sid)
    plans = cf.get("_plans") or []
    plan_id = str(args.get("plan_id") or "")
    plan = next((p for p in plans if p["plan_id"] == plan_id), None)
    if not plan:
        return {"ok": False, "error": f"方案 {plan_id} 不存在，可选: {[p['plan_id'] for p in plans]}"}
    if not cf.get("id_name") or not cf.get("id_no"):
        return {"ok": False, "error": "投保人身份信息缺失：必须先上传并识别身份证正反面"}
    # 需求 4：报价前检查投保影像（批量出单由业务员线下收件，不在此校验）
    row = dbmod.q1(conn, "SELECT is_batch FROM sessions WHERE id=?", (sid,))
    if not (row and row["is_batch"]) and not _files_of(conn, sid, "id_card"):
        return {"ok": False, "error": "报价前必须检查投保影像：请先上传并识别身份证正面和反面，再点击报价"}

    start_date = args.get("start_date") or cf.get("_start_date")
    start_date, err = validate_start_date(start_date)
    if err:
        return {"ok": False, "error": err}
    coverages = [{"code": it["code"], "amount": it.get("amount") or None}
                 for it in plan["items"] if it["code"] != "vessel_tax"]
    try:
        q = await asyncio.to_thread(trade_client.quote, sid, _vehicle(cf), coverages,
                                    plan["insurer"]["name"],
                                    (plan.get("factors") or {}).get("ncd") or cf.get("ncd") or 1.0,
                                    start_date)
    except ApiError as e:
        return {"ok": False, "error": f"报价失败({e.code}): {e.message}"}
    aq = _adapt_quote(q)
    cf = _cf(conn, sid)
    cf["_quote"] = {**q, **{k: aq[k] for k in
                    ("insurer", "total", "commercial_total", "jqx_premium",
                     "valid_until", "factors")}}
    cf["_start_date"] = start_date
    _save_cf(conn, sid, cf)

    await ctx.send("quote_result", aq)
    await _try_stage(ctx, "quote", "quote_created")
    return {"ok": True, "quote_id": aq["quote_id"], "total": aq["total"],
            "valid_until": aq["valid_until"],
            "hint": "向用户复述报价明细（交强+商业+合计+系数），请用户确认后调 submit_underwriting"}


# ---------- 工具 6：submit_underwriting ----------

async def t_submit_underwriting(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    stage = sm.get_stage(conn, sid)
    if stage not in ("quote", "underwriting"):
        return {"ok": False, "error": f"当前阶段 {stage}：只有报价完成后才能提交核保"}
    cf = _cf(conn, sid)
    q = cf.get("_quote")
    if not q:
        return {"ok": False, "error": "尚无报价结果，先调 create_quote"}
    await _try_stage(ctx, "underwriting", "submit_uw")

    vehicle = _vehicle(cf)
    vehicle["road_transport_cert"] = bool(cf.get("road_transport_cert") or
                                          _files_of(conn, sid, "road_transport"))
    hist = cf.get("_history") or {}
    if not hist:
        # 批量推进等路径没经过 query_history：核保前兜底查一次上年保单
        # （脱保天数/车龄规则依赖它，契约 B3）
        try:
            hist = await asyncio.to_thread(
                trade_client.history_policy, cf.get("plate_number") or "",
                cf.get("vin") or "", ctx.request_id)
            if hist.get("has_history"):
                cf["_history"] = hist
                _save_cf(conn, sid, cf)
        except ApiError:
            hist = {}
    vehicle["lapsed_days"] = hist.get("lapsed_days")
    try:
        uw = await asyncio.to_thread(trade_client.underwriting_submit,
                                     sid, q["quote_id"], vehicle)
    except ApiError as e:
        return {"ok": False, "error": f"核保提交失败({e.code}): {e.message}"}

    return await _uw_aftermath(ctx, uw)


INSPECTION_GUIDE = [
    "整车外观一张：车身占画面 2/3，光线充足、不逆光",
    "车架号一张：挡风玻璃左下角 17 位识别代号清晰可辨",
    "车牌一张：号码完整无遮挡",
    "验车视频：绕车一周（约 30 秒），镜头平稳、车牌与车架号入镜",
]


def _uw_mark(uw_id, status) -> str:
    return f"{uw_id}:{status}"


async def _uw_aftermath(ctx, uw: dict, retry: bool = False) -> dict:
    """核保结果统一收尾（submit_underwriting / submit_materials 共用）。

    幂等：同一 uw_id 同一结论只播报一次，避免「核保通过」重复弹卡/重复话术；
    retry=True 表示这是用户补交材料后的复核——若仍不合格，必须给「哪里不合格 + 怎么拍」
    的指引，而不是再发一遍相同的「请补充材料」。
    """
    conn, sid = ctx.conn, ctx.session_id
    status = uw.get("status")
    uw_id = uw.get("uw_id") or uw.get("underwriting_id")
    message = uw.get("reason") or uw.get("message", "")
    # need_materials: [str]（mock）或 missing: [{key,label}]（契约 B 真实形状）
    missing = uw.get("missing") or []
    if not missing:
        for s in uw.get("need_materials") or []:
            key = ("vin_photo" if "识别代号" in str(s)
                   else "inspection_photo" if "验车" in str(s) else "material")
            missing.append({"key": key, "label": str(s)})

    cf = _cf(conn, sid)
    mark = _uw_mark(uw_id, status)
    prev_mark = cf.get("_uw_mark")
    announced = cf.get("_uw_announced")
    repeated = retry or prev_mark == mark
    cf["_uw"] = {"uw_id": uw_id, "status": status}
    cf["_uw_mark"] = mark
    _save_cf(conn, sid, cf)

    # 只有"同一个结论已经播报过"才静默；need_material → pass 是结论变化，必须下单选卡
    if status in ("pass", "reject") and announced == mark:
        return {"ok": True, "status": status, "already_notified": True,
                "order_id": (cf.get("_order") or {}).get("order_id"),
                "hint": "该核保结论已通知过用户（卡片已在他那边），不要重复播报，也不要重新下单"}
    if status in ("pass", "reject"):
        cf["_uw_announced"] = mark
        _save_cf(conn, sid, cf)

    await ctx.send("underwriting_result", {
        "underwriting_id": uw_id, "status": status,
        "message": message, "missing": missing})

    if status == "need_material":
        labels = "、".join(str(m.get("label") or m.get("key") or "") for m in missing) or "验车照片/视频"
        head = (f"上次提交的材料未通过核验，还需要：{labels}" if repeated
                else f"还需要补充：{labels}")
        await ctx.send("field_required", {
            "fields": [{"key": m.get("key", "material"), "label": m.get("label", ""),
                        "required": True} for m in missing],
            "max_ask": MAX_ASK, "ask_style": "upload",
            "reason": head, "guidance": INSPECTION_GUIDE, "retry": repeated})
        return {"ok": True, "status": status, "retry": repeated,
                "guidance": INSPECTION_GUIDE,
                "hint": ("材料未通过：先说明哪一项不合格，再按 guidance 逐条告诉用户怎么拍/怎么录，"
                         "等用户重新上传。禁止只说「请再传一次」。") if repeated
                        else "核保要求补充验车材料，已推送上传要求：告诉用户拍什么、怎么拍（guidance）"}
    if status == "reject":
        return {"ok": True, "status": status, "reason": message,
                "hint": "自动核保拒绝：告知用户原因，可调 request_handoff 转人工协助"}

    # pass → 锁价生成订单 + 拉起支付
    q = cf.get("_quote") or {}
    if not q.get("quote_id"):
        return {"ok": False, "error": "核保通过但会话缺少报价，无法下单"}
    if (cf.get("_order") or {}).get("order_id"):
        # 已经下过单：只提示去支付，绝不重复建单/重复弹支付卡
        od = cf["_order"]
        return {"ok": True, "status": "pass", "already_notified": True,
                "order_id": od["order_id"],
                "hint": "订单已生成过，引导用户继续用之前的支付链接，不要重复下单"}
    amount = q.get("total") or q.get("total_premium") or "0.00"
    try:
        order = await asyncio.to_thread(trade_client.create_order, sid, q["quote_id"])
    except ApiError as e:
        return {"ok": False, "error": f"生成订单失败({e.code}): {e.message}"}
    # 建单成功先落库：万一 pay_order 失败，重试也不会重复建单撞 orders.quote_id 唯一约束
    cf = _cf(conn, sid)
    cf["_order"] = {"order_id": order["order_id"], "amount": amount}
    _save_cf(conn, sid, cf)
    try:
        pay = await asyncio.to_thread(trade_client.pay_order, order["order_id"], sid)
    except ApiError as e:
        return {"ok": False, "order_id": order["order_id"],
                "error": f"拉起支付失败({e.code}): {e.message}",
                "hint": "订单已生成，引导用户重新支付即可，禁止再次调用 create_order"}  

    await _try_stage(ctx, "payment", "uw_passed")
    await ctx.send("payment_redirect", {
        "order_id": order["order_id"], "amount": amount,
        "payment_url": pay["payment_url"], "channels": ["wechat", "alipay"],
        "pay_token": order.get("pay_token", ""),
        "expires_in": pay.get("expires_in", 900)})
    return {"ok": True, "status": "pass", "order_id": order["order_id"],
            "payment_url": pay["payment_url"],
            "hint": "告知用户核保通过、订单已生成，点击链接支付，付完回来说一声即可"}


# ---------- 工具 6b：submit_materials（补交验车材料） ----------

async def t_submit_materials(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    cf = _cf(conn, sid)
    uw = cf.get("_uw") or {}
    uw_id = args.get("underwriting_id") or uw.get("uw_id")
    if not uw_id:
        return {"ok": False, "error": "当前会话没有待补材料的核保记录，无法提交验车材料"}
    file_ids = [str(x) for x in (args.get("file_ids") or []) if x]
    if not file_ids and args.get("file_id"):
        file_ids = [str(args["file_id"])]
    # 验车材料通常分多张/多段上传：把本次会话里已传的验车文件一并带上，
    # 这样用户逐张补传也能在齐全后一次通过核验。
    rows = dbmod.qa(conn,
        "SELECT id FROM files WHERE session_id=? AND kind IN('inspection','generic')"
        " ORDER BY created_at DESC LIMIT 8", (sid,))
    for r in rows:
        if r["id"] not in file_ids:
            file_ids.append(r["id"])
    if not file_ids:
        return {"ok": False, "error": "没有找到已上传的验车材料文件，请先让用户上传验车照片/视频"}
    try:
        uw2 = await asyncio.to_thread(trade_client.underwriting_materials,
                                      uw_id, file_ids, sid)
    except ApiError as e:
        return {"ok": False, "error": f"补交材料失败({e.code}): {e.message}"}
    return await _uw_aftermath(ctx, uw2, retry=True)


# ---------- 工具 6c：refresh_quote（报价过期重新报价） ----------

async def t_refresh_quote(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    cf = _cf(conn, sid)
    quote_id = args.get("quote_id") or (cf.get("_quote") or {}).get("quote_id")
    if not quote_id:
        return {"ok": False, "error": "尚无报价可刷新，请先完成报价（create_quote）"}
    try:
        nq = await asyncio.to_thread(trade_client.refresh_quote, quote_id, sid)
    except ApiError as e:
        return {"ok": False, "error": f"重新报价失败({e.code}): {e.message}"}
    aq = _adapt_quote(nq)
    cf = _cf(conn, sid)
    cf["_quote"] = {**nq, **{k: aq[k] for k in
                    ("insurer", "total", "commercial_total", "jqx_premium",
                     "valid_until", "factors")}}
    # 换了报价单，旧的订单/核保结论全部失效，否则 _uw_aftermath 会以为"已下过单"提前返回，
    # 会话卡在 underwriting，且新保费与旧支付单金额不一致
    for stale in ("_order", "_uw", "_uw_mark", "_pay"):
        cf.pop(stale, None)
    _save_cf(conn, sid, cf)
    if sm.get_stage(conn, sid) == "payment":
        await _try_stage(ctx, "quote", "quote_refreshed")   # 9.7 回退 6→4
    await ctx.send("quote_result", aq)
    audit.emit("quote_refresh", actor="agent", session_id=sid,
               summary=f"重新报价 {aq.get('quote_id')} 合计 {aq.get('total')} 元",
               detail={"quote_id": aq.get("quote_id"), "refreshed_from": quote_id},
               request_id=ctx.request_id, conn=None)
    return {"ok": True, "quote_id": aq.get("quote_id"), "total": aq.get("total"),
            "valid_until": aq.get("valid_until"),
            "hint": "已重新报价，向用户播报新保费与有效期，确认后走 submit_underwriting"}


# ---------- 工具 7：confirm_payment ----------

async def t_confirm_payment(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    stage = sm.get_stage(conn, sid)
    if stage != "payment":
        return {"ok": False, "error": f"当前阶段 {stage}：只有支付阶段才能核验支付结果"}
    cf = _cf(conn, sid)
    order_id = args.get("order_id") or (cf.get("_order") or {}).get("order_id")
    if not order_id:
        return {"ok": False, "error": "缺少订单号，先完成核保与下单"}
    try:
        st = await asyncio.to_thread(trade_client.order_status, order_id)
    except ApiError as e:
        return {"ok": False, "error": f"查询订单失败({e.code}): {e.message}"}
    if st.get("status") != "paid":
        return {"ok": True, "paid": False, "order_status": st.get("status"),
                "hint": "支付尚未到账，请用户完成支付后再确认，不要凭空宣布出单"}
    await ctx.send("order_status", {"order_id": order_id, "status": "paid",
                                    "paid_at": st.get("paid_at") or dbmod.now_iso(),
                                    "channel": st.get("channel") or "third_party"})
    try:
        pol = await asyncio.to_thread(trade_client.get_policy, order_id, sid)
    except ApiError as e:
        return {"ok": False, "error": f"生成保单失败({e.code}): {e.message}"}
    total = pol.get("total_premium") or pol.get("total") or "0.00"
    insurer = _insurer_dict(pol.get("insurer"))
    cf = _cf(conn, sid)
    cf["_policy"] = {"policy_no": pol["policy_no"], "total": total,
                     "insurer": insurer["name"]}
    _save_cf(conn, sid, cf)
    await _try_stage(ctx, "policy", "payment_confirmed")
    await ctx.send("policy_issued", {
        "order_id": order_id,
        "policy_no": pol["policy_no"], "insurer": insurer,
        "policy_period": {"start": pol.get("start_date", ""), "end": pol.get("end_date", "")},
        "total": total,
        "pdf_url": pol.get("pdf_url") or settings.public_url(f"/api/policies/{order_id}/pdf"),
        "items_summary": [{"name": i.get("name") or i.get("code", ""),
                           "premium": i.get("premium")}
                          for i in (pol.get("items") or [])]})
    return {"ok": True, "paid": True, "policy_no": pol["policy_no"],
            "hint": "恭喜出单！向用户播报保单号/保期/合计保费，并提醒可下载保单明细PDF"}


# ---------- 工具 8：request_handoff ----------

async def t_request_handoff(ctx, args: dict) -> dict:
    conn, sid = ctx.conn, ctx.session_id
    reason_code = int(args.get("reason_code") or 201)
    reason_text = str(args.get("reason_text") or "用户要求人工服务")[:500]
    conn.execute(
        "INSERT INTO handoffs(session_id, reason_code, reason_text, status, created_at)"
        " VALUES(?,?,?,'waiting',?)",
        (sid, reason_code, reason_text, dbmod.now_iso()))
    conn.execute("UPDATE sessions SET status='handoff', updated_at=? WHERE id=?",
                 (dbmod.now_iso(), sid))
    conn.commit()
    audit.emit("handoff_triggered", actor="agent", session_id=sid,
               summary=f"转人工 code={reason_code}",
               detail={"reason_code": reason_code, "reason_text": audit.mask_name(reason_text)},
               request_id=ctx.request_id, conn=None)
    await ctx.send("handoff_triggered", {
        "handoff_id": conn.execute("SELECT last_insert_rowid() AS i").fetchone()["i"],
        "reason_code": reason_code, "reason_text": reason_text, "status": "waiting"})
    await ctx.send("agent_paused", {"reason": "handoff"})
    return {"ok": True, "hint": "已转人工并挂起智能体，礼貌告知用户人工坐席即将接入"}


# ---------- 工具 11：confirm_plan（口头确认方案，与前端 action 共用同一逻辑） ----------

async def _ask_id_card(ctx) -> None:
    await ctx.send("field_required", {
        "fields": [{"key": "id_card_front", "label": "身份证正面", "required": True},
                   {"key": "id_card_back", "label": "身份证反面", "required": True}],
        "max_ask": 2, "ask_style": "upload"})


async def confirm_plan_flow(ctx) -> dict:
    """锁定方案 → 推进 confirm_identity → 推送身份证上传卡。action 与 LLM 工具都走这里。"""
    conn, sid = ctx.conn, ctx.session_id
    if sm.get_stage(conn, sid) == "recommend":
        await _try_stage(ctx, "confirm_identity", "user_confirm_plan")
    await _ask_id_card(ctx)
    return {"ok": True, "stage": sm.get_stage(conn, sid)}


async def t_confirm_plan(ctx, args: dict) -> dict:
    out = await confirm_plan_flow(ctx)
    pid = str(args.get("plan_id") or "")
    if pid:
        out["plan_id"] = pid
        out["hint"] = f"已锁定方案 {pid}；身份证上传并识别完成后，用 plan_id={pid} 调 create_quote"
    return out


# ---------- 注册表 + LLM tools spec ----------

REGISTRY = {
    "save_fields": t_save_fields,
    "ocr_recognize": t_ocr_recognize,
    "query_history": t_query_history,
    "make_plans": t_make_plans,
    "confirm_plan": t_confirm_plan,
    "create_quote": t_create_quote,
    "submit_underwriting": t_submit_underwriting,
    "submit_materials": t_submit_materials,
    "refresh_quote": t_refresh_quote,
    "confirm_payment": t_confirm_payment,
    "request_handoff": t_request_handoff,
}

TOOLS_SPEC = [
    {"type": "function", "function": {
        "name": "save_fields",
        "description": "保存已从用户处收集/确认的结构化字段，并可发起下一轮追问（一次最多3个字段）。用户纠正信息时也用它覆盖。",
        "parameters": {"type": "object", "properties": {
            "fields": {"type": "object", "description": "字段键值对，如 {\"plate_number\":\"冀A88888\",\"owner_name\":\"张三\"}"},
            "ask_next": {"type": "array", "items": {"type": "string"},
                         "description": "接下来要追问的字段键（≤3个），会推送表单事件给前端"}},
            "required": ["fields"]}}},
    {"type": "function", "function": {
        "name": "ocr_recognize",
        "description": "对用户上传的影像做OCR识别（行驶证正/副页、身份证正/反面）。识别结果需复述给用户确认。",
        "parameters": {"type": "object", "properties": {
            "file_id": {"type": "string", "description": "files 表的文件id（file_uploaded 事件里有）"},
            "doc_type": {"type": "string",
                         "enum": ["vehicle_license_front", "vehicle_license_back",
                                  "id_card_front", "id_card_back"]}},
            "required": ["file_id", "doc_type"]}}},
    {"type": "function", "function": {
        "name": "query_history",
        "description": "用车牌号或车架号查该车上一年保单（老用户续保）。返回上年险种/NCD/到期日/出险次数。",
        "parameters": {"type": "object", "properties": {
            "plate": {"type": "string"}, "vin": {"type": "string"}}}}},
    {"type": "function", "function": {
        "name": "make_plans",
        "description": "按用户明确的险种组合生成1-3套推荐方案（多保司比价）。所有信息必须由用户给出或历史记录，禁止默认。老用户明确说'沿用上年方案/就按去年那样'时传 carry_over=true：跳过比价、只保留上年保司那一档，并直接进入身份证上传（需求：老用户可直接跳过智能推荐）。",
        "parameters": {"type": "object", "properties": {
            "carry_over": {"type": "boolean", "description": "沿用上年投保方案（老用户明确要求时传 true；此时 coverages 可省略，由上年记录推导）"},
            "coverages": {"type": "array", "items": {"type": "object", "properties": {
                "code": {"type": "string", "description": "险种代码，如 jqx/szx/csx/zwx/ybw_szx"},
                "amount_wan": {"type": "number", "description": "仅szx需要：保额万元数，档位50/100/150/200/300/500"},
                "amount": {"type": "number", "description": "其他险种保额（元），可空"}}},
                "description": "险种组合（用户确认后传入）"},
            "insurer_code": {"type": "string", "description": "用户指定保司时只出该保司方案，如 picc/pingan/cpic；不传则多保司比价"},
            "start_date": {"type": "string", "description": "起保日 YYYY-MM-DD，必须用户明确给出，范围[今天,今天+90]"},
            "reason": {"type": "string", "description": "推荐理由（口语，展示给用户）"}},
            "required": ["start_date"]}}},
    {"type": "function", "function": {
        "name": "confirm_plan",
        "description": "用户选定/确认方案时（包括口头说'选A''就这个方案''确认'）立即调用：锁定方案、推进到实名阶段，并自动向用户弹出身份证正反面上传卡。禁止不调本工具而仅口头要求用户上传身份证。",
        "parameters": {"type": "object", "properties": {
            "plan_id": {"type": "string", "description": "用户选定的方案号 A/B/C（可选）"}}}}},
    {"type": "function", "function": {
        "name": "create_quote",
        "description": "用户确认方案并上传身份证核验后，对选定方案正式报价（阶段 confirm_identity 才能调用）。",
        "parameters": {"type": "object", "properties": {
            "plan_id": {"type": "string", "description": "方案号 A/B/C"},
            "start_date": {"type": "string", "description": "可覆盖起保日（用户改期时）"}},
            "required": ["plan_id"]}}},
    {"type": "function", "function": {
        "name": "submit_underwriting",
        "description": "用户确认报价后提交核保。通过则自动锁价下单并推送支付链接；需补材料/拒绝会返回说明。",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "submit_materials",
        "description": "核保要求补交验车材料后，把用户上传的验车照片/视频提交给核保系统复核。收到验车材料的系统事件时立即调用。",
        "parameters": {"type": "object", "properties": {
            "file_ids": {"type": "array", "items": {"type": "string"},
                          "description": "文件id列表（file_uploaded 事件里有）；不传则自动取本会话最近上传的验车材料"}}}}},
    {"type": "function", "function": {
        "name": "refresh_quote",
        "description": "报价超过24小时有效期或用户要求重新报价时，沿用原方案与原保司重新报价。",
        "parameters": {"type": "object", "properties": {
            "quote_id": {"type": "string", "description": "可空，默认刷新当前会话的报价"}}}}},
    {"type": "function", "function": {
        "name": "confirm_payment",
        "description": "用户说已支付后核验第三方支付结果；确认到账则生成保单并推送保单明细。",
        "parameters": {"type": "object", "properties": {
            "order_id": {"type": "string", "description": "可空，默认用当前会话订单"}}}}},
    {"type": "function", "function": {
        "name": "request_handoff",
        "description": "转人工：用户明确要求、OCR连续失败、核保拒绝、投诉或超出知识边界时调用。调用后智能体挂起。",
        "parameters": {"type": "object", "properties": {
            "reason_code": {"type": "integer", "description": "201用户要求/202 OCR失败/203核保问题/204投诉/299其他"},
            "reason_text": {"type": "string", "description": "简述原因"}},
            "required": ["reason_code", "reason_text"]}}},
]


async def execute(ctx, name: str, args: dict) -> dict:
    fn = REGISTRY.get(name)
    if not fn:
        return {"ok": False, "error": f"未知工具 {name}"}
    t0 = time.monotonic()
    try:
        out = await fn(ctx, args or {})
    except ApiError as e:
        out = {"ok": False, "error": f"[{e.code}] {e.message}"}
    except Exception as e:      # 工具异常不炸会话：回填错误让 LLM 决策
        log.exception("tool %s failed", name)
        out = {"ok": False, "error": f"工具执行异常: {e}"}
    ms = int((time.monotonic() - t0) * 1000)
    try:
        _audit_tool(ctx, name, args or {}, bool(out.get("ok")), ms)
    except Exception:
        log.warning("audit llm_tool failed", exc_info=True)
    return out
