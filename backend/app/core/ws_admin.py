"""运营监控后台 WebSocket（契约 13.3 表 42 号）：WS /ws/admin?token=
信封同 5.2：{type, ts, session_id, data}；type=audit_event（单条实时）/ stat_update（连上即发 + 每 10s）。
权限（契约 11 节）：operator/agent 可连，其余 close 4403；token 无效 close 4401（沿用 ws_gateway 判例）。
agent 只收自己名下会话的审计事件（作用域判定复用 router_admin.scope/visible_session_ids）。
挂载：app.include_router(router)（无 /api 前缀，同 ws_gateway）。"""
import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.shared import audit
from app.shared import db as dbmod
from app.shared import security
from app.shared.errors import ApiError
from app.core.router_admin import compute_stats, visible_session_ids

router = APIRouter()
log = logging.getLogger("app.ws_admin")

STAT_INTERVAL = 10.0   # 契约 13.3：stat_update 每 10s 汇总推送


def _stat_envelope(conn, user: dict) -> dict:
    return {"type": "stat_update", "ts": dbmod.now_iso(), "session_id": None,
            "data": compute_stats(conn, user)}


@router.websocket("/ws/admin")
async def ws_admin(websocket: WebSocket):
    token = websocket.query_params.get("token", "")
    try:
        user = security.user_from_token_param(token)
    except ApiError as e:
        await websocket.close(code=4401)
        log.warning("ws/admin auth failed: %s", e.msg)
        return
    if user.get("role") not in ("operator", "agent"):
        await websocket.close(code=4403)
        log.warning("ws/admin role denied: %s", user.get("role"))
        return

    await websocket.accept()
    q = audit.subscribe()
    conn = dbmod.connect()
    is_agent = user.get("role") == "agent"
    try:
        # 连上即发一条 stat_update 快照
        await websocket.send_json(_stat_envelope(conn, user))
        owned = visible_session_ids(conn, user) if is_agent else None
        log.info("ws/admin connected: user=%s role=%s", user.get("username"), user.get("role"))
        loop = asyncio.get_running_loop()
        last_stat = loop.time()
        while True:
            try:
                ev = await asyncio.wait_for(q.get(), timeout=STAT_INTERVAL)
            except asyncio.TimeoutError:
                ev = None
            now = loop.time()
            if ev is not None:
                sid = ev.get("session_id")
                # agent 事件过滤：非名下会话不推；owned 集合随 stat 周期刷新（新会话兜底）
                if owned is None or sid in owned:
                    await websocket.send_json({
                        "type": "audit_event", "ts": dbmod.now_iso(),
                        "session_id": sid, "data": ev})
            if now - last_stat >= STAT_INTERVAL:
                last_stat = now
                await websocket.send_json(_stat_envelope(conn, user))
                if is_agent:
                    owned = visible_session_ids(conn, user)
    except (WebSocketDisconnect, RuntimeError, ConnectionError):
        pass
    finally:
        audit.unsubscribe(q)
        conn.close()
        log.info("ws/admin disconnected: user=%s", user.get("username"))
