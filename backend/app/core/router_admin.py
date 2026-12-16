"""运营监控后台 REST（契约 13.3 表 39~41 号）：
GET /admin/sessions · GET /admin/sessions/{sid}/timeline · GET /admin/stats
权限（契约 11 节）：operator 全量；agent 仅自己名下会话；user → 40301。
脱敏（契约 9.5）：messages 内容正则替换 18 位身份证 / 11 位手机号；audit detail 写入侧已脱敏，直接透传。
只读模块（契约 13.2：A 只读展示，不写）。挂载：app.include_router(router, prefix="/api")。"""
import json
import re
from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, Depends

from app.shared import db as dbmod
from app.shared import security
from app.shared.errors import ApiError, ok
from app.core import access

router = APIRouter(tags=["admin"])

ADMIN_ROLES = ("operator", "agent")

# 契约 9.5：110***********1234 / 138****1234
_ID_NO_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_TZ8 = timezone(timedelta(hours=8))


def _ts_epoch(s) -> float:
    """audit ts（ORM  naive +08 墙钟）与 messages created_at（带 +08:00）统一成时间戳排序。"""
    if not s:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(s).strip().replace(" ", "T"))
    except ValueError:
        return 0.0
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_TZ8)
    return dt.timestamp()


def mask_text(s: str) -> str:
    """输出侧脱敏：18 位身份证保 3+4，11 位手机号保 3+4。"""
    if not s:
        return s or ""
    s = _ID_NO_RE.sub(lambda m: m.group()[:3] + "*" * 11 + m.group()[-4:], s)
    s = _PHONE_RE.sub(lambda m: m.group()[:3] + "****" + m.group()[-4:], s)
    return s


def require_admin(user: dict) -> dict:
    if user.get("role") not in ADMIN_ROLES:
        raise ApiError(40301)
    return user


def scope_clause(user: dict | None) -> tuple[str | None, list]:
    """agent 作用域 SQL 片段；operator/user=None → (None, []) 表示不过滤。
    归属判定：sessions 表无 agent 归属列，handoffs 表只有 operator_id 也无法兜底 agent；
    沿用 ws_gateway.py 既有判例（sessions.user_id == 本人 uid，即 agent 自己/代客发起的会话），
    再加批量出单归属（sessions.batch_id → batches.agent_id == 本人 uid，契约 11 节"仅自己的批次"）。"""
    if user is None or user.get("role") == "operator":
        return None, []
    clause, params = access.scope_sql(user)
    return (clause or None), params


def visible_session_ids(conn, user: dict) -> set[str] | None:
    """agent 名下会话 id 集合；operator 返回 None（全量可见）。供 ws_admin 事件过滤复用。"""
    clause, params = scope_clause(user)
    if clause is None:
        return None
    rows = dbmod.qa(conn, f"SELECT s.id FROM sessions s WHERE {clause}", params)
    return {r["id"] for r in rows}


def _session_accessible(conn, row, user: dict) -> None:
    """timeline 单会话访问控制：不存在 → 40401；agent 非名下 → 40301。"""
    if row is None:
        raise ApiError(40401, "会话不存在")
    if user.get("role") == "operator":
        return
    uid = int(user.get("sub"))
    if row["user_id"] == uid:
        return
    if row["batch_id"]:
        b = dbmod.q1(conn, "SELECT agent_id FROM batches WHERE id=?", (row["batch_id"],))
        if b is not None and b["agent_id"] == uid:
            return
    raise ApiError(40301)


@router.get("/admin/sessions")
def admin_sessions(status: str = "", stage: str = "", plate: str = "",
                   page: int = 1, size: int = 20,
                   user: dict = Depends(security.current_user),
                   conn=Depends(dbmod.get_db)):
    """39 号：分页会话监控列表；status/stage 精确过滤，plate 对 plate/title LIKE；size ≤ 200。"""
    require_admin(user)
    page = max(1, page)
    size = max(1, min(size, 200))
    where: list[str] = []
    params: list = []
    clause, cparams = scope_clause(user)
    if clause:
        where.append(clause)
        params += cparams
    if status:
        where.append("s.status=?")
        params.append(status)
    else:
        # 归档/已取消默认隐藏（与 /api/sessions 一致）；显式传 status=archived 才可查
        where.append("s.status NOT IN ('archived','cancelled')")
    if stage:
        where.append("s.stage=?")
        params.append(stage)
    if plate:
        where.append("(s.plate LIKE ? OR s.title LIKE ?)")
        like = f"%{plate}%"
        params += [like, like]
    wsql = (" WHERE " + " AND ".join(where)) if where else ""
    total = dbmod.q1(conn, f"SELECT COUNT(*) AS n FROM sessions s{wsql}", params)["n"]
    rows = dbmod.qa(conn, f"""
        SELECT s.*, u.username,
               (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.id) AS msg_count
        FROM sessions s LEFT JOIN users u ON u.id=s.user_id{wsql}
        ORDER BY s.updated_at DESC LIMIT ? OFFSET ?""",
        params + [size, (page - 1) * size])
    items = []
    for r in rows:
        d = dict(r)
        d["title"] = mask_text(d.get("title") or "")
        cf = d.get("collected_fields")
        if cf:
            try:
                obj = json.loads(cf) if isinstance(cf, str) else cf
                if isinstance(obj, dict):
                    for k in obj:
                        kl = str(k).lower()
                        if any(s in kl for s in ("id_no", "id_number", "id_name", "phone", "mobile")):
                            obj[k] = mask_text(str(obj[k]))
                    d["collected_fields"] = json.dumps(obj, ensure_ascii=False)
            except Exception:
                d["collected_fields"] = mask_text(str(cf))
        items.append(d)
    return ok({"total": total, "page": page, "size": size, "list": items})


@router.get("/admin/sessions/{sid}/timeline")
def admin_timeline(sid: str, type: str = "", since_id: int = 0,
                   user: dict = Depends(security.current_user),
                   conn=Depends(dbmod.get_db)):
    """40 号：audit_events 与 messages 按时间升序合并；type 过滤事件类型，since_id 增量拉取。"""
    require_admin(user)
    row = dbmod.q1(conn, "SELECT * FROM sessions WHERE id=?", (sid,))
    _session_accessible(conn, row, user)

    asql = """SELECT id, ts, actor, event_type, summary, detail_json, request_id, batch_id
              FROM audit_events WHERE session_id=?"""
    aparams: list = [sid]
    if type:
        asql += " AND event_type=?"
        aparams.append(type)
    if since_id:
        asql += " AND id>?"
        aparams.append(since_id)
    asql += " ORDER BY ts ASC, id ASC"

    items = []
    for r in dbmod.qa(conn, asql, aparams):
        try:
            detail = json.loads(r["detail_json"] or "{}")
        except (ValueError, TypeError):
            detail = {"_raw": r["detail_json"]}
        items.append({"source": "audit", "id": r["id"], "ts": r["ts"],
                      "event_type": r["event_type"], "actor": r["actor"],
                      "summary": mask_text(r["summary"] or ""), "detail": detail,
                      "request_id": r["request_id"], "batch_id": r["batch_id"]})

    # messages 并入时间轴；type 过滤时仅当 type 命中消息类事件才带出对应 role 的消息
    want_user_msg = (not type) or type == "user_message"
    want_agent_msg = (not type) or type == "agent_message"
    if want_user_msg or want_agent_msg:
        msql = "SELECT id, created_at, role, content, msg_type FROM messages WHERE session_id=?"
        mparams: list = [sid]
        if since_id:
            msql += " AND id>?"
            mparams.append(since_id)
        msql += " ORDER BY created_at ASC, id ASC"
        for r in dbmod.qa(conn, msql, mparams):
            is_user = (r["role"] or "") == "user"
            if is_user and not want_user_msg:
                continue
            if not is_user and not want_agent_msg:
                continue
            content = mask_text(r["content"] or "")[:200]
            items.append({"source": "message", "id": r["id"], "ts": r["created_at"],
                          "event_type": "user_message" if is_user else "agent_message",
                          "actor": r["role"], "msg_type": r["msg_type"], "content": content})

    items.sort(key=lambda x: (_ts_epoch(x["ts"]), x["source"] != "audit", x["id"]))
    last_audit_id = max((i["id"] for i in items if i["source"] == "audit"), default=since_id)
    return ok({"session_id": sid, "stage": row["stage"], "status": row["status"],
               "items": items, "last_audit_id": last_audit_id})


def compute_stats(conn, user: dict | None = None) -> dict:
    """/admin/stats 与 WS stat_update 共用的统计快照（同步函数，供 ws_admin 复用）。"""
    today = date.today().isoformat() + "%"
    clause, cparams = scope_clause(user)

    def _where(extra: list[str]) -> tuple[str, list]:
        conds = ([clause] if clause else []) + extra
        return ((" WHERE " + " AND ".join(conds)) if conds else "", list(cparams))

    def _count(sql: str, extra: list[str], params: list) -> int:
        w, p = _where(extra)
        return dbmod.q1(conn, f"SELECT COUNT(*) AS n FROM sessions s{w}{sql}", p + params)["n"]

    sessions_today = _count("", ["s.created_at LIKE ?"], [today])
    sessions_active = _count("", ["s.status='active'"], [])
    w, p = _where([])
    stage_rows = dbmod.qa(conn, f"SELECT s.stage, COUNT(*) AS n FROM sessions s{w}"
                          f" GROUP BY s.stage", p)
    stage_distribution = {r["stage"]: r["n"] for r in stage_rows}

    # 漏斗：解析 sessions.stage_history，统计到达过各阶段的会话数（防御性解析 str/dict 条目）
    funnel: dict[str, int] = {}
    hist_rows = dbmod.qa(conn, f"SELECT s.stage_history FROM sessions s{w}", p)
    for r in hist_rows:
        try:
            hist = json.loads(r["stage_history"] or "[]")
        except (ValueError, TypeError):
            hist = []
        reached = set()
        for h in hist if isinstance(hist, list) else []:
            if isinstance(h, str):
                reached.add(h)
            elif isinstance(h, dict):
                v = h.get("stage") or h.get("to_stage") or h.get("to")
                if isinstance(v, str):
                    reached.add(v)
                elif isinstance(v, int):
                    reached.add(str(v))
        for st in reached:
            funnel[st] = funnel.get(st, 0) + 1

    # 业务员只能看到自己名下的数据：OCR/成交/LLM 消耗同样按可见会话收敛，
    # 否则 agent 账号能读到全站经营指标
    scoped = bool(clause)
    sess_sel = f"SELECT s.id FROM sessions s{w}" if scoped else ""

    def _scoped_count(table: str, extra: list[str], params: list) -> int:
        conds = list(extra)
        p2 = list(params)
        if scoped:
            conds.append(f"session_id IN ({sess_sel})")
            p2 = p2 + list(cparams)
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        return dbmod.q1(conn, f"SELECT COUNT(*) AS n FROM {table}{where}", p2)["n"]

    ocr_total = _scoped_count("ocr_records", [], [])
    ocr_success = _scoped_count("ocr_records", ["success=1"], [])
    ocr_rate = round(ocr_success / ocr_total, 4) if ocr_total else None

    ev_today: dict[str, int] = {}
    for et in ("quote", "quote_refresh", "underwriting", "policy_issued"):
        ev_today[et] = _scoped_count("audit_events", ["event_type=?", "ts LIKE ?"], [et, today])

    prompt_tokens = completion_tokens = total_tokens = 0
    llm_calls = 0
    cost = 0.0
    llm_sql = "SELECT detail_json FROM audit_events WHERE event_type='llm_call'"
    llm_params: list = []
    if scoped:
        llm_sql += f" AND session_id IN ({sess_sel})"
        llm_params = list(cparams)
    for r in dbmod.qa(conn, llm_sql, llm_params):
        llm_calls += 1
        try:
            d = json.loads(r["detail_json"] or "{}")
        except (ValueError, TypeError):
            d = {}
        if not isinstance(d, dict):
            d = {}

        def _num(key: str, d=d) -> int:
            try:
                return int(d.get(key) or 0)
            except (ValueError, TypeError):
                return 0

        prompt_tokens += _num("prompt_tokens")
        completion_tokens += _num("completion_tokens")
        total_tokens += _num("total_tokens")
        try:
            cost += float(d.get("cost") or d.get("cost_yuan") or d.get("estimated_cost") or 0)
        except (ValueError, TypeError):
            pass

    return {
        "sessions_today": sessions_today,
        "sessions_active": sessions_active,
        "stage_distribution": stage_distribution,
        "funnel": funnel,
        "ocr": {"total": ocr_total, "success": ocr_success, "success_rate": ocr_rate},
        "events_today": ev_today,
        "llm": {"calls": llm_calls, "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens, "total_tokens": total_tokens,
                "estimated_cost": round(cost, 6)},
        "generated_at": dbmod.now_iso(),
    }


@router.get("/admin/stats")
def admin_stats(user: dict = Depends(security.current_user),
                conn=Depends(dbmod.get_db)):
    """41 号：运营统计快照（今日会话/活跃/阶段分布/漏斗/OCR 成功率/今日交易事件/LLM token）。"""
    require_admin(user)
    return ok(compute_stats(conn, user))
