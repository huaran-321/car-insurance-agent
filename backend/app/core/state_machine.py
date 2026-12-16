"""七阶段状态机（契约 9.7）：阶段枚举 key 冻结，回退只能由 C 发起。
所有迁移走 transition()：校验合法性 → 更新 sessions → 写 stage_changed 审计 → 返回 WS 广播数据。"""
import json

from app.shared import audit
from app.shared import db as dbmod
from app.shared.errors import ApiError

# 冻结枚举（A 的进度条与 C 的状态机共用，禁止改名/增删）
STAGES = [
    "collect_info",      # 1 收集信息
    "recommend",         # 2 智能推荐
    "confirm_identity",  # 3 确认方案+身份证
    "quote",             # 4 报价
    "underwriting",      # 5 核保
    "payment",           # 6 支付
    "policy",            # 7 出单（终态）
]

# 合法迁移表 = 前进 + 契约 9.7 回退表
ALLOWED = {
    "collect_info":     {"recommend", "confirm_identity"},   # 老用户沿用上年方案 → 跳过推荐
    "recommend":        {"confirm_identity", "collect_info"},
    "confirm_identity": {"quote", "recommend"},                 # 改方案 → 2
    "quote":            {"underwriting", "recommend"},          # 报价阶段改方案 → 2
    "underwriting":     {"payment", "quote", "confirm_identity"},  # 重报价 → 4；补验车材料 → 3
    "payment":          {"policy", "quote"},                    # 报价过期 → 4
    "policy":           set(),                                  # 终态
}


def get_stage(conn, session_id: str) -> str:
    row = dbmod.q1(conn, "SELECT stage FROM sessions WHERE id=?", (session_id,))
    if row is None:
        raise ApiError(40401, "会话不存在")
    return row["stage"]


def can_transition(from_stage: str, to_stage: str) -> bool:
    return to_stage in ALLOWED.get(from_stage, set())


def transition(conn, session_id: str, to_stage: str, trigger: str,
               actor: str = "system", request_id: str | None = None) -> dict:
    """执行迁移并返回可直接经 WS 广播的 data 体。非法迁移抛 40901。"""
    if to_stage not in STAGES:
        raise ApiError(40001, "未知阶段: " + str(to_stage))
    row = dbmod.q1(conn, "SELECT stage, stage_history FROM sessions WHERE id=?", (session_id,))
    if row is None:
        raise ApiError(40401, "会话不存在")
    from_stage = row["stage"]
    if from_stage == to_stage:
        return {"from": from_stage, "to": to_stage, "trigger": trigger,
                "ts": dbmod.now_iso(), "changed": False}
    if not can_transition(from_stage, to_stage):
        raise ApiError(40901, f"非法阶段迁移 {from_stage} → {to_stage}")
    history = json.loads(row["stage_history"] or "[]")
    now = dbmod.now_iso()
    history.append({"stage": to_stage, "ts": now, "trigger": trigger})
    cur = conn.execute(
        "UPDATE sessions SET stage=?, stage_history=?, updated_at=? WHERE id=? AND stage=?",
        (to_stage, json.dumps(history, ensure_ascii=False), now, session_id, from_stage),
    )
    if cur.rowcount == 0:      # 并发下 stage 已被他人改动（CAS 失败）
        conn.rollback()
        raise ApiError(40901, "会话阶段已被并发修改，请重试: " + from_stage + " -> " + to_stage)
    conn.commit()
    data = {"from": from_stage, "to": to_stage, "trigger": trigger, "ts": now, "changed": True}
    audit.emit("stage_changed", actor, session_id=session_id,
               summary=f"{from_stage} → {to_stage} ({trigger})",
               detail=data, request_id=request_id, conn=None)
    return data
