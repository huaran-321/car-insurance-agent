"""报价单生命周期：暂存（draft）与收口（purge）。

设计目标（对应需求："先暂时保存，支付完成之后只保存用户支付的那个"）：

1. 报价 / 比价产生的 quote 一律是 **draft（暂存）**，不是正式报价单；
2. 用户下单时该 quote 变 `ordered`（锁价），此时再也不会被清理；
3. 支付成功那一刻，把**同一台车**上所有没被支付过的 draft 连同 plan / plan_item /
   underwriting 一起删掉，只留下这一单；
4. 用户始终不支付也没关系：`purge_stale()` 会在下次报价时把超过 TTL 的 draft 扫掉。

保留的是"证据"，删掉的是"中间态"：
- 保留：quotes(status=ordered) + plans + plan_items + orders + payments + policies + audit_events；
- 删除：其它 draft 的 quotes / plans / plan_items / underwritings；
- 审计：每次清理写一条 `quote_drafts_purged`，说明删了谁、为什么删。

开关（环境变量）：
- `TRADE_DRAFT_TTL_HOURS`  暂存报价保留小时数，默认 24（契约报价有效期同为 24h）
- `TRADE_KEEP_DRAFTS=1`    完全关闭清理（调试用，库会像以前一样只增不减）
"""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Iterable, Optional

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ...shared import audit, timeutil
from ..models import Order, Plan, PlanItem, Quote, Underwriting

DRAFT = "draft"          # 暂存：算过价、没下单、随时可丢
ACTIVE = "active"        # 可下单（历史值 / 取消订单后释放锁价）
ORDERED = "ordered"      # 已下单锁价，不可清理
EXPIRED = "expired"      # 已过期


def ttl_hours() -> int:
    try:
        return max(1, int(os.getenv("TRADE_DRAFT_TTL_HOURS", "24")))
    except (TypeError, ValueError):
        return 24


def enabled() -> bool:
    return os.getenv("TRADE_KEEP_DRAFTS", "0") not in ("1", "true", "yes")


def is_draft(row: Quote) -> bool:
    return row.status == DRAFT


# --------------------------------------------------------------------------- #
# 清理一个 quote 及其附属数据
# --------------------------------------------------------------------------- #
def _drop_quotes(db: Session, rows: Iterable[Quote]) -> dict:
    """物理删除一批 draft 报价，连同 plan / plan_items / underwriting。

    顺序：underwriting(引用 quote) → quote(引用 plan) → plan(级联 plan_items)。
    有订单引用的 quote 一律跳过（那是"下过单没付钱"，属于用户还在走流程）。
    """
    rows = list(rows)
    if not rows:
        return {"quotes": 0, "plans": 0, "plan_items": 0, "underwritings": 0, "skipped": 0}

    ids = [r.id for r in rows]
    ordered = set(
        db.scalars(select(Order.quote_id).where(Order.quote_id.in_(ids))).all()
    )
    rows = [r for r in rows if r.id not in ordered]
    skipped = len(ids) - len(rows)
    if not rows:
        return {"quotes": 0, "plans": 0, "plan_items": 0, "underwritings": 0, "skipped": skipped}

    ids = [r.id for r in rows]
    plan_ids = [r.plan_id for r in rows if r.plan_id]

    n_uw = db.execute(delete(Underwriting).where(Underwriting.quote_id.in_(ids))).rowcount or 0
    n_items = 0
    if plan_ids:
        n_items = (
            db.execute(delete(PlanItem).where(PlanItem.plan_id.in_(plan_ids))).rowcount or 0
        )
    n_q = db.execute(delete(Quote).where(Quote.id.in_(ids))).rowcount or 0
    n_plan = 0
    if plan_ids:
        # 只删没有任何 quote / order 再引用的 plan
        used = set(
            db.scalars(select(Quote.plan_id).where(Quote.plan_id.in_(plan_ids))).all()
        )
        free = [p for p in plan_ids if p not in used]
        if free:
            n_plan = db.execute(delete(Plan).where(Plan.id.in_(free))).rowcount or 0
    db.flush()
    return {
        "quotes": n_q,
        "plans": n_plan,
        "plan_items": n_items,
        "underwritings": n_uw,
        "skipped": skipped,
    }


# --------------------------------------------------------------------------- #
# 支付成功后：只留支付的那一个
# --------------------------------------------------------------------------- #
def purge_siblings(
    db: Session,
    *,
    quote: Quote,
    request_id: Optional[str] = None,
) -> dict:
    """支付成功后收口：删掉同一台车上所有没被支付的暂存报价。

    判断口径是「车」而不是「会话」：一份车险保单最终只对应一台车，
    用户在 3 个会话里比过价，付完钱之后那 3 批草稿都没有再存在的意义。
    """
    if not enabled():
        return {"enabled": False, "quotes": 0, "plans": 0, "plan_items": 0, "underwritings": 0, "skipped": 0}

    stmt = select(Quote).where(Quote.status == DRAFT, Quote.id != quote.id)
    if quote.plate:
        stmt = stmt.where(Quote.plate == quote.plate)
    rows = db.scalars(stmt).all()
    stats = _drop_quotes(db, rows)
    stats["enabled"] = True
    stats["keep"] = quote.id
    stats["plate"] = quote.plate

    audit.emit(
        "quote_drafts_purged",
        actor="trade",
        session_id=quote.session_id,
        request_id=request_id,
        db=db,
        summary=(
            f"支付完成收口 {quote.plate or '-'}：保留 {quote.id}，"
            f"清理暂存报价 {stats['quotes']} 条 / 方案 {stats['plans']} 个 / 明细 {stats['plan_items']} 行"
        ),
        detail=stats,
    )
    return stats


# --------------------------------------------------------------------------- #
# 兜底：没人支付的暂存报价，到点自己消失
# --------------------------------------------------------------------------- #
def purge_stale(
    db: Session,
    *,
    hours: Optional[int] = None,
    emit_audit: bool = False,
) -> dict:
    """清理超过 TTL 且从未下单的暂存报价（默认 24 小时）。"""
    if not enabled():
        return {"enabled": False, "quotes": 0, "plans": 0, "plan_items": 0, "underwritings": 0, "skipped": 0}

    hours = ttl_hours() if hours is None else max(0, hours)
    deadline = timeutil.now() - timedelta(hours=hours)
    rows = db.scalars(
        select(Quote).where(Quote.status == DRAFT, Quote.created_at < deadline)
    ).all()
    stats = _drop_quotes(db, rows)
    stats["enabled"] = True
    stats["hours"] = hours

    if emit_audit and stats["quotes"]:
        audit.emit(
            "quote_drafts_purged",
            actor="trade",
            db=db,
            summary=f"清理超期暂存报价（>{hours}h）{stats['quotes']} 条",
            detail=stats,
        )
    return stats


def stats(db: Session) -> dict:
    """当前各状态的报价条数，用于自检 / 演示页展示。"""
    rows = db.execute(
        select(Quote.status, Quote.created_at).where(True)
    ).all()
    by_status: dict[str, int] = {}
    for st, _ in rows:
        by_status[st or "-"] = by_status.get(st or "-", 0) + 1
    return {
        "total": len(rows),
        "by_status": by_status,
        "drafts": by_status.get(DRAFT, 0),
        "ttl_hours": ttl_hours(),
        "purge_enabled": enabled(),
    }
