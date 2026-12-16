"""会话 CRUD（契约 5.1 总表 3~7、38 号）。权限范围见契约 11 节角色矩阵。"""
import json
import uuid

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.shared import db as dbmod
from app.shared import security
from app.shared.config import settings
from app.shared.errors import ApiError, ok
from app.core.state_machine import STAGES
from app.core import access, presence

router = APIRouter(prefix="/sessions", tags=["sessions"])


class CreateSessionReq(BaseModel):
    plate: str | None = None
    vin: str | None = None
    title: str | None = None


class ArchiveReq(BaseModel):
    ids: list[str]


def _scope_cond(user: dict) -> tuple[str, list]:
    """operator 全量；user 见自己；agent 见自己 + 名下客户 + 自己批次（access.scope_sql）。"""
    return access.scope_sql(user)


def _public(row) -> dict:
    d = dict(row)
    d["collected_fields"] = json.loads(d.get("collected_fields") or "{}")
    d["stage_history"] = json.loads(d.get("stage_history") or "[]")
    return d


def get_session_or_403(conn, session_id: str, user: dict) -> dict:
    row = dbmod.q1(conn, "SELECT * FROM sessions WHERE id=?", (session_id,))
    if row is None or row["status"] == "archived":
        # 归档会话对前端不可见（数据仍在库中，需要时人工查库）
        raise ApiError(40401, "会话不存在")
    if not access.can_access(conn, row, user):
        raise ApiError(40301, "无权访问该会话")
    return _public(row)


@router.get("/{session_id}/handoff")
def session_handoff(session_id: str, user: dict = Depends(security.current_user),
                    conn=Depends(dbmod.get_db)):
    """用户侧查询人工接管状态 + 客服在线（前端 5 秒轮询，决定「客服已接管/暂时离开」）。"""
    row = dbmod.q1(conn, "SELECT id,user_id,status,batch_id FROM sessions WHERE id=?",
                   (session_id,))
    if row is None:
        raise ApiError(40401, "会话不存在")
    if not access.can_access(conn, row, user):
        raise ApiError(40301, "无权访问该会话")
    h = dbmod.q1(conn, """SELECT id,status,operator_id,reason_code,reason_text,created_at
        FROM handoffs WHERE session_id=? AND status IN ('waiting','active')
        ORDER BY id DESC LIMIT 1""", (session_id,))
    if h is None:
        return ok({"handoff": None, "presence": presence.get(session_id)})
    op_name = None
    if h["operator_id"]:
        u = dbmod.q1(conn, "SELECT username FROM users WHERE id=?", (h["operator_id"],))
        op_name = u["username"] if u else None
    return ok({"handoff": {"id": h["id"], "status": h["status"],
                           "operator": op_name, "reason_code": h["reason_code"],
                           "reason_text": h["reason_text"], "created_at": h["created_at"]},
               "presence": presence.get(session_id)})


@router.post("")
def create_session(body: CreateSessionReq, user: dict = Depends(security.current_user),
                   conn=Depends(dbmod.get_db)):
    now = dbmod.now_iso()
    sid = uuid.uuid4().hex[:12]
    title = body.title or body.plate or "新会话"
    conn.execute(
        "INSERT INTO sessions(id,user_id,plate,vin,title,stage,status,created_at,updated_at)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (sid, int(user["sub"]), body.plate, body.vin, title,
         STAGES[0], "active", now, now),
    )
    conn.commit()
    return ok({"id": sid, "title": title, "stage": STAGES[0], "status": "active",
               "ws_url": settings.ws_url(f"/ws/chat/{sid}")})


@router.get("")
def list_sessions(plate: str | None = None, status: str | None = None,
                  user: dict = Depends(security.current_user),
                  conn=Depends(dbmod.get_db)):
    # 附带最后一条消息用于侧栏预览（user 消息 content 可能是 JSON，由前端解析）
    sql = ("SELECT s.*, (SELECT m.content FROM messages m WHERE m.session_id=s.id"
           " AND m.role IN('user','assistant','human') AND m.content!=''"
           " ORDER BY m.id DESC LIMIT 1) AS last_message FROM sessions s")
    # 归档/已取消会话强制排除：status=archived 显式查询也只会得到空集
    conds, params = ["s.status NOT IN ('archived','cancelled')"], []
    scope, scope_params = _scope_cond(user)
    if scope:
        conds.append(scope); params.extend(scope_params)
    if plate:
        conds.append("s.plate=?"); params.append(plate)
    if status:
        conds.append("s.status=?"); params.append(status)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY s.updated_at DESC LIMIT 200"
    return ok([_public(r) for r in dbmod.qa(conn, sql, tuple(params))])


@router.get("/{session_id}")
def get_session(session_id: str, user: dict = Depends(security.current_user),
                conn=Depends(dbmod.get_db)):
    return ok(get_session_or_403(conn, session_id, user))


@router.get("/{session_id}/messages")
def list_messages(session_id: str, since_id: int = 0,
                  user: dict = Depends(security.current_user),
                  conn=Depends(dbmod.get_db)):
    get_session_or_403(conn, session_id, user)
    rows = dbmod.qa(conn,
        "SELECT * FROM messages WHERE session_id=? AND id>? ORDER BY id LIMIT 500",
        (session_id, since_id))
    return ok([{**dict(r), "meta": json.loads(r["meta"] or "{}")} for r in rows])


@router.get("/{session_id}/state")
def get_state(session_id: str, user: dict = Depends(security.current_user),
              conn=Depends(dbmod.get_db)):
    """前端刷新/重连后恢复界面（契约 38 号）。pending_actions 由编排器补全，骨架期返回空。"""
    s = get_session_or_403(conn, session_id, user)
    return ok({"stage": s["stage"], "status": s["status"],
               "collected_fields": s["collected_fields"],
               "pending_actions": [], "updated_at": s["updated_at"]})


@router.delete("/{session_id}")
def archive_session(session_id: str, user: dict = Depends(security.current_user),
                    conn=Depends(dbmod.get_db)):
    """归档会话（软删除升级）：数据完整保留在库中，但所有前端接口不再可见。幂等。"""
    get_session_or_403(conn, session_id, user)  # 权限校验（已归档则 40401，幂等语义）
    conn.execute("UPDATE sessions SET status='archived', updated_at=? WHERE id=?",
                 (dbmod.now_iso(), session_id))
    conn.commit()
    return ok({"id": session_id, "status": "archived"})


@router.post("/archive")
def archive_sessions(body: ArchiveReq, user: dict = Depends(security.current_user),
                     conn=Depends(dbmod.get_db)):
    """批量归档：多选管理入口。不存在/无权/已归档的 id 记入 skipped，不中断其余。"""
    archived, skipped = [], []
    now = dbmod.now_iso()
    for sid in dict.fromkeys(body.ids or []):  # 去重保序
        row = dbmod.q1(conn, "SELECT id, user_id, status FROM sessions WHERE id=?", (sid,))
        if (row is None or row["status"] == "archived"
                or (user.get("role") != "operator" and row["user_id"] != int(user["sub"]))):
            skipped.append(sid)
            continue
        conn.execute("UPDATE sessions SET status='archived', updated_at=? WHERE id=?", (now, sid))
        archived.append(sid)
    conn.commit()
    return ok({"archived": archived, "skipped": skipped, "count": len(archived)})
