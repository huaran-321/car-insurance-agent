"""转人工平台 REST（契约 5.1 表 23~26 号 + 9.8 挂起协议）：
POST /handoff 触发（复用 tools.t_request_handoff，保证与 LLM 工具同一套协议）
GET /handoff/queue 客服待接管列表 · POST /handoff/{id}/reply 人工回复注入会话
POST /handoff/{id}/close 结束接管归还会话（agent_resumed）
权限（契约 11 节）：queue/reply/close 仅 operator；trigger 任意登录角色（user 限本人会话）。"""
import json

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel

from app.shared import audit
from app.shared import db as dbmod
from app.shared import security
from app.shared.errors import ApiError, ok

from . import presence, tools
from .ws_gateway import WsContext, hub

router = APIRouter(prefix="/handoff", tags=["handoff"])


class TriggerReq(BaseModel):
    session_id: str
    reason_code: int = 201
    reason_text: str = "用户要求人工服务"


class ReplyReq(BaseModel):
    text: str


class CloseReq(BaseModel):
    resolution: str = ""


def require_operator(user: dict) -> dict:
    if user.get("role") != "operator":
        raise ApiError(40301)
    return user


def _session_row(conn, sid: str):
    row = dbmod.q1(conn, "SELECT * FROM sessions WHERE id=?", (sid,))
    if row is None:
        raise ApiError(40401, "会话不存在")
    return row


@router.post("")
async def trigger_handoff(body: TriggerReq, user: dict = Depends(security.current_user),
                          conn=Depends(dbmod.get_db),
                          x_request_id: str | None = Header(default=None, alias="X-Request-Id")):
    """23 号：触发转人工（与 LLM 工具 request_handoff 完全同一条路径）。"""
    sess = _session_row(conn, body.session_id)
    if user["role"] != "operator" and sess["user_id"] != int(user["sub"]):
        # 业务员同样只能操作自己名下（含自己批次）的会话
        own = bool(sess["batch_id"]) and (dbmod.q1(
            conn, "SELECT agent_id FROM batches WHERE id=?", (sess["batch_id"],)) or {}).get("agent_id") == int(user["sub"])
        if not own:
            raise ApiError(40301)
    ctx = WsContext(conn, body.session_id, user, x_request_id or "")
    out = await tools.t_request_handoff(ctx, {"reason_code": body.reason_code,
                                              "reason_text": body.reason_text})
    return ok(out)


@router.get("/queue")
def handoff_queue(user: dict = Depends(security.current_user),
                  conn=Depends(dbmod.get_db)):
    """24 号：客服视角待接管/接管中列表（含会话车牌与最近一条用户消息作上下文）。"""
    require_operator(user)
    rows = dbmod.qa(conn, """
        SELECT h.id, h.session_id, h.reason_code, h.reason_text, h.status,
               h.operator_id, h.created_at, s.plate, s.stage, s.title
        FROM handoffs h LEFT JOIN sessions s ON s.id = h.session_id
        WHERE h.status IN ('waiting','active')
          AND COALESCE(s.status,'') NOT IN ('archived','cancelled')
        ORDER BY h.status DESC, h.id""")
    out = []
    for r in rows:
        d = dict(r)
        # 编排器落库的 msg_type 是 user_message（不是 text），两者都要认
        last = dbmod.q1(conn, """SELECT content, created_at FROM messages
            WHERE session_id=? AND role='user' AND COALESCE(content,'') <> ''
            ORDER BY id DESC LIMIT 1""", (d["session_id"],))
        d["last_user_message"] = dict(last) if last else None
        d["presence"] = presence.get(d["session_id"])
        out.append(d)
    return ok({"total": len(out), "list": out})


@router.post("/{handoff_id}/reply")
async def handoff_reply(handoff_id: int, body: ReplyReq,
                        user: dict = Depends(security.current_user),
                        conn=Depends(dbmod.get_db),
                        x_request_id: str | None = Header(default=None, alias="X-Request-Id")):
    """25 号：人工回复 {text} → WS handoff_message 注入会话 + 落 messages（契约 9.8）。
    首次回复自动 waiting→active 接管。"""
    require_operator(user)
    text = (body.text or "").strip()
    if not text:
        raise ApiError(42201, "回复内容不能为空")
    h = dbmod.q1(conn, "SELECT * FROM handoffs WHERE id=?", (handoff_id,))
    if h is None:
        raise ApiError(40401, "转人工记录不存在")
    if h["status"] == "closed":
        raise ApiError(40901, "该会话已归还智能体，无法继续人工回复")
    sid = h["session_id"]
    if h["status"] == "waiting":
        conn.execute("UPDATE handoffs SET status='active', operator_id=? WHERE id=?",
                     (int(user["sub"]), handoff_id))
    # 注入会话：role=assistant/msg_type=text → 归还后 LLM 上下文自然衔接
    conn.execute(
        "INSERT INTO messages(session_id,role,content,msg_type,meta,request_id,created_at)"
        " VALUES(?, 'assistant', ?, 'text', ?, ?, ?)",
        (sid, text[:2000], json.dumps({"via": "handoff", "operator": user["username"]},
                                       ensure_ascii=False),
         x_request_id or "", dbmod.now_iso()))
    conn.commit()
    presence.touch(sid, user["sub"], user.get("username", ""))
    await hub.send_event(sid, "handoff_message", {"text": text,
                                                  "operator": user["username"]})
    return ok({"handoff_id": handoff_id, "status": "active", "delivered": True})


@router.post("/{handoff_id}/close")
async def handoff_close(handoff_id: int, body: CloseReq,
                        user: dict = Depends(security.current_user),
                        conn=Depends(dbmod.get_db),
                        x_request_id: str | None = Header(default=None, alias="X-Request-Id")):
    """26 号：结束接管 → 会话归还智能体（9.8：handoff_closed + agent_resumed）。"""
    require_operator(user)
    h = dbmod.q1(conn, "SELECT * FROM handoffs WHERE id=?", (handoff_id,))
    if h is None:
        raise ApiError(40401, "转人工记录不存在")
    if h["status"] == "closed":
        raise ApiError(40901, "该记录已关闭")
    sid = h["session_id"]
    conn.execute("UPDATE handoffs SET status='closed', operator_id=?, resolution=?, closed_at=?"
                 " WHERE id=?", (int(user["sub"]), (body.resolution or "")[:500],
                                 dbmod.now_iso(), handoff_id))
    conn.execute("UPDATE sessions SET status='active', updated_at=? WHERE id=?",
                 (dbmod.now_iso(), sid))
    conn.commit()
    audit.emit("handoff_closed", actor=user["username"], session_id=sid,
               summary=f"人工接管结束 handoff={handoff_id}",
               detail={"handoff_id": handoff_id, "resolution": audit.mask_text(body.resolution or "")},
               request_id=x_request_id, conn=None)
    presence.leave(sid)
    await hub.send_event(sid, "handoff_presence",
                         {"status": "closed", "operator": None, "online": False})
    await hub.send_event(sid, "handoff_closed",
                         {"handoff_id": handoff_id, "resolution": body.resolution or ""})
    await hub.send_event(sid, "agent_resumed", {"reason": "handoff_closed"})
    return ok({"handoff_id": handoff_id, "status": "closed", "session_id": sid})



class PresenceReq(BaseModel):
    """心跳请求体：客服身份由 JWT 决定，body 仅留扩展位。"""
    note: str | None = None


@router.post("/{handoff_id}/presence")
async def handoff_presence(handoff_id: int, body: PresenceReq | None = None,
                           user: dict = Depends(security.current_user),
                           conn=Depends(dbmod.get_db)):
    """客服心跳（前端 5 秒一次）：首次进入自动认领 waiting→active，并广播在线。"""
    require_operator(user)
    h = dbmod.q1(conn, "SELECT * FROM handoffs WHERE id=?", (handoff_id,))
    if h is None:
        raise ApiError(40401, "转人工记录不存在")
    if h["status"] == "closed":
        raise ApiError(40901, "该会话已归还智能体，无法再接管")
    sid = h["session_id"]
    row = dbmod.q1(conn, "SELECT status FROM sessions WHERE id=?", (sid,))
    if row is None or row["status"] in ("archived", "cancelled"):
        raise ApiError(40401, "会话已归档或删除，无需接管")
    if h["status"] == "waiting":
        conn.execute("UPDATE handoffs SET status='active', operator_id=? WHERE id=?",
                     (int(user["sub"]), handoff_id))
        conn.commit()
        audit.emit("handoff_taken", actor=user.get("username", "operator"), session_id=sid,
                   summary="客服进入接管面板，会话已接管", detail={"handoff_id": handoff_id},
                   conn=None)
    p = presence.touch(sid, user["sub"], user.get("username", ""))
    await hub.send_event(sid, "handoff_presence",
                         {"status": "active", "operator": p["operator"], "online": True})
    return ok({"handoff_id": handoff_id, "session_id": sid, "status": "active", **p})


@router.post("/{handoff_id}/leave")
async def handoff_leave(handoff_id: int, user: dict = Depends(security.current_user),
                        conn=Depends(dbmod.get_db)):
    """客服离开面板：清在线状态并广播「暂时离开」（接管关系保留，可回来续接）。"""
    require_operator(user)
    h = dbmod.q1(conn, "SELECT * FROM handoffs WHERE id=?", (handoff_id,))
    if h is None:
        raise ApiError(40401, "转人工记录不存在")
    sid = h["session_id"]
    p = presence.leave(sid, int(user["sub"]))
    await hub.send_event(sid, "handoff_presence",
                         {"status": h["status"], "operator": p["operator"], "online": False})
    return ok({"handoff_id": handoff_id, "session_id": sid, **p})
