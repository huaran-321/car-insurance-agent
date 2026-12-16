"""批量出单（契约 5.1 表 27~29/35 号 + 9.9 模板列）——业务员与用户的唯一区别（需求文档）。
GET /batch/template Excel模板下载 · POST /batch/import 导入建会话
GET /batch/{id} 每车状态汇总 · POST /batch/{id}/advance 批量推进(confirm_plan/quote/underwrite)
权限（契约 11 节）：agent 仅自己的批次，operator 全量，user → 40301。
推进内部复用 tools.execute 同一套硬规则（禁止默认三者保额/起保日），批量不放水。"""
import io
import json
import re
import uuid
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Header, UploadFile
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from pydantic import BaseModel

from app.shared import audit
from app.shared import db as dbmod
from app.shared import security
from app.shared.errors import ApiError, ok

from . import state_machine as sm
from . import tools
from .ws_gateway import WsContext, hub

router = APIRouter(prefix="/batch", tags=["batch"])

BATCH_ROLES = ("agent", "operator")

# 契约 9.9 模板列（* 为必填）
TEMPLATE_COLS = ["车牌号*", "车架号", "车主姓名*", "车主证件号*", "手机号", "使用性质",
                 "品牌型号", "方案口语", "意向保司", "期望起保日"]
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 500
COL_KEYS = {"车牌号": "plate", "车架号": "vin", "车主姓名": "owner_name",
            "车主证件号": "id_no", "手机号": "phone", "使用性质": "use_nature",
            "品牌型号": "brand_model", "方案口语": "plan_text",
            "意向保司": "insurer_pref", "期望起保日": "start_date"}

# 方案口语 → 险种代码（关键词法；三者保额必须显式写明，禁止默认）
_PLAN_KEYWORDS = [
    ("交强", "jqx"), ("车损", "csx"), ("医保外", "ybw_szx"), ("划痕", "hhx"),
    ("代步", "dbx"), ("精神损害", "jsfwj"), ("专修", "zdxlc"), ("货物", "czhwx"),
    ("增值", "zzfw"), ("节假日", "jjr_fb"), ("驾乘", "jcx_person"), ("座位", "zwx"),
]
_SZX_RE = re.compile(r"(?:三者|三责|第三者)\s*([0-9]+)\s*万?")
_SZX_BARE_RE = re.compile(r"三者|三责|第三者|交三")
_INSURER_ALIAS = {"人保": "picc", "人保财险": "picc", "picc": "picc",
                  "平安": "pingan", "平安财险": "pingan", "pingan": "pingan",
                  "太保": "cpic", "太平洋": "cpic", "太保财险": "cpic", "cpic": "cpic"}


def parse_plan_text(text: str) -> tuple[list | None, str | None]:
    """'交强+三者200万+车损' → [{code,amount_wan?}]。解析不出/缺保额 → 错误（禁止默认）。"""
    text = str(text or "").strip()
    if not text:
        return None, "方案口语为空：批量出单也禁止默认险种组合，请在Excel写明（如：交强+三者200万+车损）"
    if "全险" in text:
        return None, "「全险」含义不明确（Sheet1：全险禁默认），请写明具体险种与三者保额"
    codes = []
    for kw, code in _PLAN_KEYWORDS:
        if kw in text and code not in codes:
            codes.append(code)
    m = _SZX_RE.search(text)
    if m:
        if "szx" not in codes:
            codes.append("szx")
        amount_wan = int(m.group(1))
    elif _SZX_BARE_RE.search(text):
        return None, "三者险未写明保额档位（禁止默认），请写明如「三者200万」"
    else:
        amount_wan = None
    if not codes:
        return None, f"无法从「{text}」解析出险种，请用如「交强+三者200万+车损」的写法"
    out = []
    for c in codes:
        item = {"code": c}
        if c == "szx" and amount_wan:
            item["amount_wan"] = amount_wan
        out.append(item)
    return out, None


def require_batch_role(user: dict) -> dict:
    if user.get("role") not in BATCH_ROLES:
        raise ApiError(40301)
    return user


def _load_batch(conn, batch_id: str, user: dict):
    b = dbmod.q1(conn, "SELECT * FROM batches WHERE id=?", (batch_id,))
    if b is None:
        raise ApiError(40401, "批次不存在")
    if user["role"] == "agent" and b["agent_id"] != int(user["sub"]):
        raise ApiError(40301)
    return b


def _norm_cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v).strip()


# ---------- 35 号：模板下载 ----------

@router.get("/template")
def batch_template(user: dict = Depends(security.current_user)):
    require_batch_role(user)
    wb = Workbook()
    ws = wb.active
    ws.title = "批量导入"
    ws.append(TEMPLATE_COLS)
    ws.append(["冀A12345", "LFV2A21J8N5000001", "李四", "130102199203074321",
               "13800001111", "非营运", "大众牌SVW71416QR",
               "交强+三者200万+车损", "人保", (date.today() + timedelta(days=1)).isoformat()])
    for col, w in zip("ABCDEFGHIJ", (12, 22, 10, 22, 14, 10, 20, 24, 8, 12)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=batch_template.xlsx"})


def _save_item(conn, batch_id, rno, session_id, get, status, invalid_reason):
    """batch_items 逐行留痕（含无效行），供后台核对导入结果。"""
    conn.execute(
        "INSERT INTO batch_items(batch_id,row_no,session_id,plate,vin,owner_name,"
        "owner_id_no,phone,use_nature,brand_model,plan_text,insurer_text,start_date,"
        "status,invalid_reason,stage) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (batch_id, rno, session_id, get("plate"), get("vin") or None,
         get("owner_name"), get("id_no"), get("phone") or None,
         get("use_nature") or None, get("brand_model") or None,
         get("plan_text") or None, get("insurer_pref") or None,
         get("start_date") or None, status, invalid_reason or None,
         "collect_info" if session_id else None))


# ---------- 27 号：导入 ----------

@router.post("/import")
async def batch_import(file: UploadFile,
                       user: dict = Depends(security.current_user),
                       conn=Depends(dbmod.get_db),
                       x_request_id: str | None = Header(default=None, alias="X-Request-Id")):
    require_batch_role(user)
    raw = await file.read()
    # 上限：5MB 文件 / 500 车。批量出单是代客操作，超量应拆批，不能一口气把内存和 DB 事务撑爆
    if len(raw) > MAX_IMPORT_BYTES:
        raise ApiError(42201, f"Excel 超过 {MAX_IMPORT_BYTES // 1024 // 1024}MB，请拆分后重新导入")
    try:
        wb = load_workbook(io.BytesIO(raw), read_only=True)
    except Exception as e:
        raise ApiError(42201, f"Excel 解析失败: {type(e).__name__}")
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if len(rows) < 2:
        raise ApiError(42201, "Excel 无数据行（第一行须为表头，见 /batch/template）")
    if len(rows) - 1 > MAX_IMPORT_ROWS:
        raise ApiError(42201, f"单批最多 {MAX_IMPORT_ROWS} 辆车，当前 {len(rows) - 1} 辆，请拆分导入")
    header = [_norm_cell(h).rstrip("*") for h in rows[0]]
    idx = {}
    for i, h in enumerate(header):
        if h in COL_KEYS:
            idx[COL_KEYS[h]] = i
    for need in ("plate", "owner_name", "id_no"):
        if need not in idx:
            raise ApiError(42201, f"模板缺少必填列：{need}（用 GET /batch/template 下载标准模板）")

    batch_id = "B" + uuid.uuid4().hex[:8].upper()
    now = dbmod.now_iso()
    sessions_out, errors = [], []
    uid = int(user["sub"])
    for rno, row in enumerate(rows[1:], start=2):
        get = lambda k: _norm_cell(row[idx[k]]) if k in idx and idx[k] < len(row) else ""
        plate = get("plate")
        if not plate:
            continue
        owner, id_no = get("owner_name"), get("id_no")
        if not owner or not id_no:
            errors.append({"row": rno, "plate": plate, "error": "车主姓名/证件号必填"})
            continue
        cf = {"plate_number": plate, "vin": get("vin") or None,
              "owner_name": owner, "id_name": owner, "id_no": id_no,
              "phone": get("phone") or None, "use_nature": get("use_nature") or None,
              "brand_model": get("brand_model") or None,
              "_plan_text": get("plan_text"), "_insurer_pref": get("insurer_pref"),
              "_start_date_want": get("start_date")}
        sid = uuid.uuid4().hex[:12]
        conn.execute(
            "INSERT INTO sessions(id,user_id,plate,vin,title,stage,stage_history,status,"
            "collected_fields,is_batch,batch_id,created_at,updated_at)"
            " VALUES(?,?,?,?,?,'collect_info','[]','active',?,1,?,?,?)",
            (sid, uid, plate, cf["vin"], plate,
             json.dumps(cf, ensure_ascii=False), batch_id, now, now))
        _save_item(conn, batch_id, rno, sid, get, "imported", "")
        sessions_out.append({"session_id": sid, "plate": plate})
    for e in errors:
        _save_item(conn, batch_id, e["row"], None,
                   lambda k, _e=e: _norm_cell(rows[_e["row"] - 1][idx[k]]) if k in idx and idx[k] < len(rows[_e["row"] - 1]) else "",
                   "invalid", e["error"])
    if not sessions_out:
        raise ApiError(42201, f"无有效车辆行: {errors[:5]}")
    conn.execute("INSERT INTO batches(id,agent_id,filename,total,status,created_at)"
                 " VALUES(?,?,?,?, 'imported', ?)",
                 (batch_id, uid, file.filename or "import.xlsx", len(sessions_out), now))
    conn.commit()
    audit.emit("batch_advance", actor=user["username"], batch_id=batch_id,
               summary=f"批量导入 {len(sessions_out)} 车（{file.filename}）",
               detail={"action": "import", "total": len(sessions_out),
                       "errors": len(errors), "filename": file.filename},
               request_id=x_request_id, conn=None)
    return ok({"batch_id": batch_id, "total": len(sessions_out),
               "sessions": sessions_out, "row_errors": errors})


# ---------- 28 号：批次状态 ----------

@router.get("/{batch_id}")
def batch_status(batch_id: str, user: dict = Depends(security.current_user),
                 conn=Depends(dbmod.get_db)):
    require_batch_role(user)
    b = _load_batch(conn, batch_id, user)
    rows = dbmod.qa(conn, "SELECT id,plate,stage,status,collected_fields,updated_at"
                          " FROM sessions WHERE batch_id=? ORDER BY plate", (batch_id,))
    items = []
    for r in rows:
        try:
            cf = json.loads(r["collected_fields"] or "{}")
        except ValueError:
            cf = {}
        items.append({
            "session_id": r["id"], "plate": r["plate"], "stage": r["stage"],
            "session_status": r["status"], "status_text": cf.get("_batch_status", ""),
            "quote_total": (cf.get("_quote") or {}).get("total"),
            "insurer": ((cf.get("_quote") or {}).get("insurer") or {}).get("name")
                       if isinstance((cf.get("_quote") or {}).get("insurer"), dict) else None,
            "uw_status": (cf.get("_uw") or {}).get("status"),
            "order_id": (cf.get("_order") or {}).get("order_id"),
            "policy_no": (cf.get("_policy") or {}).get("policy_no"),
            "updated_at": r["updated_at"]})
    return ok({"batch": dict(b), "items": items})


# ---------- 29 号：批量推进 ----------

class AdvanceReq(BaseModel):
    action: str   # confirm_plan | quote | underwrite


async def _advance_one(conn, sess, user, action, batch_id, x_request_id):
    """单车推进：复用 tools.execute（硬规则同一套）。返回 status_text。"""
    sid = sess["id"]
    ctx = WsContext(conn, sid, user, x_request_id or "")
    cf = tools._cf(conn, sid)
    stage = sm.get_stage(conn, sid)

    if action == "confirm_plan":
        if not cf.get("_plans"):
            coverages, err = parse_plan_text(cf.get("_plan_text"))
            if err:
                return False, err
            args = {"coverages": coverages, "start_date": cf.get("_start_date_want") or None,
                    "reason": "批量出单：按Excel方案口语生成"}
            pref = _INSURER_ALIAS.get(str(cf.get("_insurer_pref") or "").strip())
            if pref:
                args["insurer_code"] = pref
            out = await tools.execute(ctx, "make_plans", args)
            if not out.get("ok"):
                return False, out.get("error", "生成方案失败")
        stage = sm.get_stage(conn, sid)
        if stage == "recommend":
            sm.transition(conn, sid, "confirm_identity", "batch_confirm_plan",
                          actor=user["username"], request_id=x_request_id)
        return True, "方案已确认（身份信息来自Excel导入）"

    if action == "quote":
        if not cf.get("_plans"):
            ok_, msg = await _advance_one(conn, sess, user, "confirm_plan", batch_id, x_request_id)
            if not ok_:
                return False, msg
            cf = tools._cf(conn, sid)
        stage = sm.get_stage(conn, sid)
        if stage == "recommend":
            sm.transition(conn, sid, "confirm_identity", "batch_confirm_plan",
                          actor=user["username"], request_id=x_request_id)
        if stage == "collect_info":
            return False, "尚未生成方案，无法报价"
        if sm.get_stage(conn, sid) in ("quote", "underwriting", "payment", "policy"):
            return True, "已有报价 " + str((cf.get("_quote") or {}).get("quote_id", ""))
        pref = _INSURER_ALIAS.get(str(cf.get("_insurer_pref") or "").strip())
        plan_id = "A"
        if pref:
            for p in cf.get("_plans") or []:
                if (p.get("insurer") or {}).get("code") == pref:
                    plan_id = p["plan_id"]
                    break
        out = await tools.execute(ctx, "create_quote", {"plan_id": plan_id})
        if not out.get("ok"):
            return False, out.get("error", "报价失败")
        return True, f"报价成功 {out.get('total')}元 {out.get('quote_id')}"

    if action == "underwrite":
        stage = sm.get_stage(conn, sid)
        if stage in ("payment", "policy"):
            return True, "已核保通过（订单 " + str((cf.get("_order") or {}).get("order_id", "")) + "）"
        if stage not in ("quote", "underwriting"):
            return False, f"当前阶段 {stage}：须先批量报价"
        out = await tools.execute(ctx, "submit_underwriting", {})
        if not out.get("ok"):
            return False, out.get("error", "核保失败")
        st = out.get("status")
        if st == "pass":
            return True, "核保通过，订单 " + str(out.get("order_id", "")) + " 待支付"
        if st == "need_material":
            return False, "核保要求补验车材料（单车会话内处理）"
        return False, "核保拒绝: " + str(out.get("reason", ""))

    return False, f"未知动作 {action}"


@router.post("/{batch_id}/advance")
async def batch_advance(batch_id: str, body: AdvanceReq,
                        user: dict = Depends(security.current_user),
                        conn=Depends(dbmod.get_db),
                        x_request_id: str | None = Header(default=None, alias="X-Request-Id")):
    require_batch_role(user)
    _load_batch(conn, batch_id, user)
    if body.action not in ("confirm_plan", "quote", "underwrite"):
        raise ApiError(42201, "action 必须是 confirm_plan/quote/underwrite")
    # 推进互斥：抢占式声明 advancing，并发重复 advance 拒绝（40901）
    cur = conn.execute(
        "UPDATE batches SET status='advancing' WHERE id=? AND status IN ('active','imported')",
        (batch_id,))
    conn.commit()
    if cur.rowcount == 0:
        raise ApiError(40901, "该批次正在推进中，请勿重复操作")
    try:
        rows = dbmod.qa(conn, "SELECT * FROM sessions WHERE batch_id=? ORDER BY plate", (batch_id,))
        results = []
        n_ok = n_fail = 0
        for sess in rows:
            sid, plate = sess["id"], sess["plate"]
            if sess["status"] == "handoff":
                ok_, msg = False, "会话已转人工，批量跳过"
            elif sess["stage"] == "policy":
                ok_, msg = True, "已出单 " + str((tools._cf(conn, sid).get("_policy") or {}).get("policy_no", ""))
            else:
                try:
                    ok_, msg = await _advance_one(conn, dict(sess), user, body.action,
                                                  batch_id, x_request_id)
                except ApiError as e:
                    ok_, msg = False, f"{e.code}: {e.message}"
                except Exception as e:
                    ok_, msg = False, f"{type(e).__name__}: {e}"
            # 状态回写 + batch_item_status 实时推送（契约 5.2）
            cf = tools._cf(conn, sid)
            cf["_batch_status"] = msg
            tools._save_cf(conn, sid, cf)
            stage = sm.get_stage(conn, sid)
            await hub.send_event(sid, "batch_item_status",
                                 {"batch_id": batch_id, "plate": plate, "stage": stage,
                                  "status_text": msg, "ok": ok_})
            n_ok += 1 if ok_ else 0
            n_fail += 0 if ok_ else 1
            results.append({"session_id": sid, "plate": plate, "stage": stage,
                            "ok": ok_, "status_text": msg})
    finally:
        conn.execute("UPDATE batches SET status='active' WHERE id=?", (batch_id,))
        conn.commit()
    audit.emit("batch_advance", actor=user["username"], batch_id=batch_id,
               summary=f"批量推进 {body.action}: 成功{n_ok}/失败{n_fail}",
               detail={"action": body.action, "ok": n_ok, "fail": n_fail},
               request_id=x_request_id, conn=None)
    return ok({"batch_id": batch_id, "action": body.action,
               "ok": n_ok, "fail": n_fail, "results": results})
