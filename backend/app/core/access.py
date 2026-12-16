"""会话归属判定（需求原文：用户登录到智能体时会自带一个业务员的 ID）。

- user    ：只看自己
- agent   ：自己的 + 自己名下客户（users.agent_id == 我的工号）的 + 自己批次里的
- operator：全量
"""
from app.shared import db as dbmod


def agent_no(user: dict | None) -> str:
    return str((user or {}).get("agent_id") or "").strip()


def _is_batch_owner(conn, batch_id, uid: int) -> bool:
    if not batch_id:
        return False
    row = dbmod.q1(conn, "SELECT agent_id FROM batches WHERE id=?", (batch_id,))
    return bool(row) and int(row["agent_id"] or 0) == uid


def _user_agent_no(conn, user_id) -> str:
    row = dbmod.q1(conn, "SELECT agent_id FROM users WHERE id=?", (user_id,))
    return str(row["agent_id"] or "").strip() if row else ""


def can_access(conn, row, user: dict) -> bool:
    role = user.get("role")
    if role == "operator":
        return True
    uid = int(user.get("sub") or 0)
    if int(row["user_id"] or 0) == uid:
        return True
    if role != "agent":
        return False
    if _is_batch_owner(conn, row["batch_id"], uid):
        return True
    no = agent_no(user)
    return bool(no) and _user_agent_no(conn, row["user_id"]) == no


def scope_sql(user: dict, alias: str = "s") -> tuple[str, list]:
    """列表查询的 WHERE 片段（不含 WHERE 关键字）；("", []) 表示不过滤。"""
    role = user.get("role")
    if role == "operator":
        return "", []
    uid = int(user.get("sub") or 0)
    if role != "agent":
        return alias + ".user_id=?", [uid]
    conds = [alias + ".user_id=?",
             alias + ".batch_id IN (SELECT id FROM batches WHERE agent_id=?)"]
    params = [uid, uid]
    no = agent_no(user)
    if no:
        conds.append(alias + ".user_id IN (SELECT id FROM users WHERE agent_id=?)")
        params.append(no)
    return "(" + " OR ".join(conds) + ")", params
