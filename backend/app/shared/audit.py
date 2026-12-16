"""全链路审计（契约 13 节）：emit() 双写 —— 落库 audit_events + 广播到 /ws/admin 订阅者。

合并自 C 版与 B 交付包版：
- 表结构为 ORM AuditEvent（与 B 交易域同一个 Base.metadata）；
- C 侧调用姿势保持兼容：emit(event_type, actor, session_id=..., conn=...)，conn 参数保留但忽略
  （ORM 自开事务；WAL 下与请求连接并发安全）；返回事件 id（int）；
- B 侧调用姿势：emit(event_type, actor=..., db=session, ...)，随业务事务提交；
- 脱敏统一走 mask.mask_deep（契约 9.5）。
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import DateTime, Integer, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import mask, timeutil
from .db import Base, get_engine, new_session

logger = logging.getLogger("app.shared.audit")
log = logger  # C 旧代码别名

#: 事件类型枚举（契约 13.1，冻结）
EVENT_TYPES = (
    "stage_changed",
    "user_message",
    "agent_message",
    "llm_call",
    "llm_tool",
    "ocr_call",
    "quote",
    "quote_refresh",
    "underwriting",
    "order_created",
    "payment_callback",
    "payment_confirmed",
    "policy_issued",
    "handoff_triggered",
    "handoff_closed",
    "batch_advance",
    "error",
)

ACTORS = ("user", "llm", "trade", "agent", "system")

DETAIL_MAX_CHARS = 4000


class AuditEvent(Base):
    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=timeutil.now, index=True, nullable=False)
    session_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    batch_id: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    actor: Mapped[str] = mapped_column(String(16), default="system", nullable=False)
    event_type: Mapped[str] = mapped_column(String(32), index=True, nullable=False)
    summary: Mapped[Optional[str]] = mapped_column(String(512))
    detail_json: Mapped[Optional[str]] = mapped_column(Text)
    request_id: Mapped[Optional[str]] = mapped_column(String(64))


def ensure_table() -> None:
    """幂等建表：C 的 init_db 不再建 audit_events，改由这里统一建。"""
    AuditEvent.__table__.create(bind=get_engine(), checkfirst=True)


# --------------------------------------------------------------------------- #
# 内存广播：/ws/admin 订阅
# --------------------------------------------------------------------------- #
class AuditHub:
    def __init__(self) -> None:
        self._subs: "set[asyncio.Queue]" = set()

    def subscribe(self, maxsize: int = 500) -> "asyncio.Queue":
        q: "asyncio.Queue" = asyncio.Queue(maxsize=maxsize)
        self._subs.add(q)
        return q

    def unsubscribe(self, q: "asyncio.Queue") -> None:
        self._subs.discard(q)

    @property
    def subscriber_count(self) -> int:
        return len(self._subs)

    def publish(self, event: Dict[str, Any]) -> None:
        for q in list(self._subs):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(event)
                except Exception:  # pragma: no cover
                    pass
            except Exception:  # pragma: no cover
                pass


audit_hub = AuditHub()

# C 旧接口别名
subscribe = audit_hub.subscribe
unsubscribe = audit_hub.unsubscribe


# --------------------------------------------------------------------------- #
# 脱敏别名（契约 9.5；C 旧代码从 audit 导入这三个）
# --------------------------------------------------------------------------- #
mask_id_no = mask.mask_id_number
mask_phone = mask.mask_phone
mask_name = mask.mask_name
mask_text = mask.mask_text


# --------------------------------------------------------------------------- #
# 写入
# --------------------------------------------------------------------------- #
def _dumps(detail: Any) -> Optional[str]:
    if detail is None:
        return None
    try:
        text = json.dumps(mask.mask_deep(detail), ensure_ascii=False, default=str, separators=(",", ":"))
    except Exception:  # pragma: no cover
        text = str(detail)[:DETAIL_MAX_CHARS]
    return text[:DETAIL_MAX_CHARS]


def emit_core(
    event_type: str,
    *,
    session_id: Optional[str] = None,
    actor: str = "system",
    summary: str = "",
    detail: Any = None,
    request_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    db: Optional[Session] = None,
    publish: bool = True,
) -> Optional[Dict[str, Any]]:
    """写一条审计事件，永不抛异常。db 传入则随调用方事务提交。"""
    try:
        now = timeutil.now()
        row = AuditEvent(
            ts=now,
            session_id=session_id,
            batch_id=batch_id,
            actor=actor,
            event_type=event_type,
            summary=mask.mask_text(summary, 500),
            detail_json=_dumps(detail),
            request_id=request_id,
        )
        if db is not None:
            db.add(row)
            db.flush()
        else:
            own = new_session()
            try:
                own.add(row)
                own.commit()
            finally:
                own.close()

        payload = {
            "id": row.id,
            "ts": timeutil.iso(now),
            "session_id": session_id,
            "batch_id": batch_id,
            "actor": actor,
            "event_type": event_type,
            "summary": row.summary,
            "detail": json.loads(row.detail_json) if row.detail_json else None,
            "request_id": request_id,
        }
        if publish:
            audit_hub.publish(payload)
        return payload
    except Exception as exc:  # pragma: no cover
        logger.warning("audit emit failed type=%s: %s", event_type, exc)
        return None


def emit(
    event_type: str,
    actor: str = "system",
    session_id: Optional[str] = None,
    summary: str = "",
    detail: Any = None,
    request_id: Optional[str] = None,
    batch_id: Optional[str] = None,
    conn=None,  # noqa: ARG001  C 旧签名保留；ORM 自开事务，忽略原始连接
    db: Optional[Session] = None,
    publish: bool = True,
) -> int:
    """C/B 通用入口。返回事件 id（失败 -1）。"""
    payload = emit_core(
        event_type,
        session_id=session_id,
        actor=actor,
        summary=summary,
        detail=detail,
        request_id=request_id,
        batch_id=batch_id,
        db=db,
        publish=publish,
    )
    return int(payload["id"]) if payload else -1


def emit_quote(**kw) -> Optional[Dict[str, Any]]:  # noqa: ANN003
    return emit_core("quote", actor="trade", **kw)


def emit_underwriting(**kw) -> Optional[Dict[str, Any]]:  # noqa: ANN003
    return emit_core("underwriting", actor="trade", **kw)


def emit_order(**kw) -> Optional[Dict[str, Any]]:  # noqa: ANN003
    return emit_core("order_created", actor="trade", **kw)


def emit_payment(**kw) -> Optional[Dict[str, Any]]:  # noqa: ANN003
    return emit_core("payment_callback", actor="trade", **kw)


def emit_policy(**kw) -> Optional[Dict[str, Any]]:  # noqa: ANN003
    return emit_core("policy_issued", actor="trade", **kw)


# --------------------------------------------------------------------------- #
# 读取（40 号接口 / trade_api.timeline 复用）
# --------------------------------------------------------------------------- #
def query_timeline(
    db: Session,
    session_id: str,
    event_type: Optional[str] = None,
    since_id: int = 0,
    limit: int = 200,
) -> Dict[str, Any]:
    stmt = select(AuditEvent).where(AuditEvent.session_id == session_id)
    if event_type:
        stmt = stmt.where(AuditEvent.event_type == event_type)
    if since_id:
        stmt = stmt.where(AuditEvent.id > int(since_id))
    stmt = stmt.order_by(AuditEvent.id.asc()).limit(min(limit, 500))
    rows = list(db.scalars(stmt))
    items: List[Dict[str, Any]] = [
        {
            "id": r.id,
            "ts": timeutil.iso(r.ts),
            "event_type": r.event_type,
            "actor": r.actor,
            "summary": r.summary,
            "detail": json.loads(r.detail_json) if r.detail_json else None,
            "request_id": r.request_id,
            "batch_id": r.batch_id,
        }
        for r in rows
    ]
    return {"items": items, "last_id": items[-1]["id"] if items else since_id,
            "has_more": len(rows) >= min(limit, 500)}
