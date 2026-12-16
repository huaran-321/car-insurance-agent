"""客服在线状态（心跳 5 秒，TTL 15 秒）。

单 worker 内存态：进程重启即清空，符合演示规模；契约里客服在线仅是展示语义，
不作为鉴权依据（鉴权仍走 JWT + 角色）。
"""

from __future__ import annotations

import time

TTL_SECONDS = 15.0

_state: dict[str, dict] = {}


def touch(session_id: str, operator_id, operator_name: str = "") -> dict:
    _state[session_id] = {
        "operator_id": str(operator_id),
        "operator": operator_name or str(operator_id),
        "ts": time.time(),
    }
    return get(session_id)


def leave(session_id: str, operator_id=None) -> dict:
    cur = _state.get(session_id)
    if cur and (operator_id is None or cur["operator_id"] == str(operator_id)):
        _state.pop(session_id, None)
    return get(session_id)


def get(session_id: str) -> dict:
    cur = _state.get(session_id)
    if not cur:
        return {"online": False, "operator": None, "seconds_since": None}
    age = time.time() - cur["ts"]
    return {"online": age <= TTL_SECONDS, "operator": cur["operator"],
            "seconds_since": int(age), "ttl": int(TTL_SECONDS)}
