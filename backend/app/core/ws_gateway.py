"""WS 网关（契约 5.2）：/ws/chat/{session_id}?token=
信封 {type, ts, session_id, mid, data}；C→S: user_message/file_uploaded/form_submit/action/resume/ping。
hub 负责：fan-out、ring buffer（resume 差量补发）、request_id 去重（5 分钟窗口，防双击重复下单）。"""
import asyncio
import json
import logging
import time
import uuid
from collections import deque

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.shared import db as dbmod
from app.shared import security
from app.shared.config import settings
from app.shared.errors import ApiError
from app.core import access, mock_ws, orchestrator

router = APIRouter()
log = logging.getLogger("app.ws")

RING_CAP = 500
DEDUP_TTL = 300.0


class Hub:
    def __init__(self):
        self.conns: dict[str, set] = {}          # session_id -> {WebSocket}
        self.rings: dict[str, deque] = {}        # session_id -> deque[(mid, envelope)]
        self.mid: dict[str, int] = {}
        self.seen_rids: dict[str, float] = {}    # request_id -> ts
        self.loop: asyncio.AbstractEventLoop | None = None

    def next_mid(self, sid: str) -> int:
        self.mid[sid] = self.mid.get(sid, 0) + 1
        return self.mid[sid]

    def sweep_rids(self):
        now = time.time()
        for rid in [r for r, ts in self.seen_rids.items() if now - ts > DEDUP_TTL]:
            self.seen_rids.pop(rid, None)

    async def send_event(self, sid: str, type_: str, data: dict) -> dict:
        env = {"type": type_, "ts": dbmod.now_iso(), "session_id": sid,
               "mid": self.next_mid(sid), "data": data}
        self.rings.setdefault(sid, deque(maxlen=RING_CAP)).append((env["mid"], env))
        dead = []
        for ws in list(self.conns.get(sid, ())):
            try:
                await ws.send_json(env)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.conns.get(sid, set()).discard(ws)
        return env

    def send_event_threadsafe(self, sid: str, type_: str, data: dict):
        """给同步代码（如 B 的交易动作回调）用的跨线程投递。"""
        if self.loop and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(self.send_event(sid, type_, data), self.loop)
        else:
            log.warning("no running loop; event dropped: %s %s", sid, type_)


hub = Hub()


class WsContext:
    def __init__(self, conn, session_id: str, user: dict, request_id: str | None):
        self.conn = conn
        self.session_id = session_id
        self.user = user
        self.request_id = request_id

    async def send(self, type_: str, data: dict):
        return await hub.send_event(self.session_id, type_, data)


@router.websocket("/ws/chat/{session_id}")
async def ws_chat(websocket: WebSocket, session_id: str):
    token = websocket.query_params.get("token", "")
    try:
        user = security.user_from_token_param(token)
    except ApiError as e:
        await websocket.close(code=4401)
        log.warning("ws auth failed for session %s: %s", session_id, e.msg)
        return

    conn = dbmod.connect()
    try:
        row = dbmod.q1(conn, "SELECT * FROM sessions WHERE id=?", (session_id,))
        if row is None or row["status"] == "archived":
            # 归档会话不可再连接（数据保留在库中，前端不可见）
            await websocket.close(code=4404)
            return
        if not access.can_access(conn, row, user):
            await websocket.close(code=4403)
            return

        await websocket.accept()
        hub.conns.setdefault(session_id, set()).add(websocket)
        log.info("ws connected: session=%s user=%s", session_id, user.get("username"))
        await hub.send_event(session_id, "connected", {
            "session_id": session_id, "stage": row["stage"], "status": row["status"],
            "server_ts": dbmod.now_iso()})

        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                await hub.send_event(session_id, "error", {"code": 40001, "msg": "JSON 解析失败"})
                continue

            mtype = msg.get("type", "")
            data = msg.get("data") or {}
            rid = msg.get("request_id") or data.get("request_id")

            if rid:
                hub.sweep_rids()
                if rid in hub.seen_rids:
                    log.info("duplicate request_id ignored: %s", rid)
                    continue
                hub.seen_rids[rid] = time.time()

            if mtype == "ping":
                await hub.send_event(session_id, "pong", {"server_ts": dbmod.now_iso()})
                continue

            if mtype == "resume":
                try:
                    last = int(data.get("last_message_id") or 0)
                except (TypeError, ValueError):
                    last = 0
                missed = [e for m, e in hub.rings.get(session_id, ()) if m > last]
                for env in missed:
                    await websocket.send_json(env)
                log.info("resume: session=%s last_mid=%s replayed=%d", session_id, last, len(missed))
                continue

            if mtype in ("user_message", "file_uploaded", "form_submit", "action"):
                if user.get("role") == "operator":
                    # 角色分离底层闸口：客服 WS 仅旁观，回复用户走人工接管平台(REST)
                    await hub.send_event(session_id, "error",
                                         {"code": 40301,
                                          "msg": "客服账号为旁观视角，回复用户请使用人工接管平台"})
                    continue
                ctx = WsContext(conn, session_id, user, rid or uuid.uuid4().hex[:12])
                try:
                    if settings.MOCK_WS:
                        await mock_ws.handle(ctx, msg)
                    else:
                        await orchestrator.handle_message(ctx, msg)
                except ApiError as e:
                    # 处理失败要把去重键撤掉：否则用户改完再发同一条（同 request_id）会被静默丢弃
                    hub.seen_rids.pop(rid, None) if rid else None
                    await hub.send_event(session_id, "error", {"code": e.code, "msg": e.msg})
                except WebSocketDisconnect:
                    raise
                except Exception:
                    hub.seen_rids.pop(rid, None) if rid else None
                    log.exception("handler crash: session=%s type=%s", session_id, mtype)
                    await hub.send_event(session_id, "error",
                                         {"code": 50001, "msg": "服务器内部错误，请重试"})
            else:
                await hub.send_event(session_id, "error",
                                     {"code": 40001, "msg": "未知消息类型: " + str(mtype)})
    except (WebSocketDisconnect, RuntimeError):
        log.info("ws disconnected: session=%s", session_id)
    finally:
        hub.conns.get(session_id, set()).discard(websocket)
        conn.close()
