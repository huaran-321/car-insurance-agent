"""知识库检索助手（契约 7.4：小库不做重 RAG，关键词命中即注入）。
- coverage_system_block / rules_system_block / field_rules_block：常驻 system prompt
- lookup / lookup_block：按用户输入做关键词检索注入（保司/场景/险种/追问）
- cp_scripts / cp_block：Sheet6 标准问答对（含禁止回答约束）
"""
import json

from app.shared import db as dbmod


def _terms(conn, category: str) -> list[dict]:
    return [dict(r) for r in dbmod.qa(conn,
            "SELECT colloquial,standard,note FROM knowledge_terms WHERE category=? ORDER BY id",
            (category,))]


def coverage_system_block(conn) -> str:
    """Sheet0 险种口语速查 → 常驻 prompt（听到口语必须先翻译复述确认）。"""
    lines = ["【险种口语速查】"]
    for t in _terms(conn, "coverage"):
        line = "- " + t["colloquial"] + " = " + t["standard"]
        if t["note"]:
            line += "；还需确认：" + t["note"]
        lines.append(line)
    return "\n".join(lines)


def rules_system_block(conn) -> str:
    """Sheet5 收集规则 → 常驻 prompt（硬规则代码层另有校验，此处让 LLM 主动遵守）。"""
    lines = ["【信息收集硬规则】"]
    for t in _terms(conn, "collect_rule"):
        lines.append("- " + t["standard"])
    return "\n".join(lines)


def _hit(colloquial: str, text_low: str) -> bool:
    """库内条目按 / 、 拆分变体，任一变体(>=2字)出现在 text 中即命中。"""
    for part in colloquial.replace("、", "/").split("/"):
        part = part.strip().strip("「」 ")
        if len(part) >= 2 and part.lower() in text_low:
            return True
    return False


def lookup(conn, text: str, limit: int = 10) -> dict:
    """对一句用户输入做关键词命中检索，返回 {coverage, followup, insurer, scene}。"""
    text_low = text.lower()
    out = {"coverage": [], "followup": [], "insurer": [], "scene": []}
    for t in _terms(conn, "coverage"):
        if _hit(t["colloquial"], text_low):
            out["coverage"].append(t)
    for t in _terms(conn, "followup"):
        if _hit(t["colloquial"], text_low):
            out["followup"].append(t)
    for r in dbmod.qa(conn, "SELECT alias,full_name FROM insurers_alias"):
        if _hit(r["alias"], text_low):
            out["insurer"].append({"alias": r["alias"], "full_name": r["full_name"]})
    for r in dbmod.qa(conn, "SELECT colloquial,guidance FROM scenes"):
        if _hit(r["colloquial"], text_low):
            out["scene"].append(dict(r))
    for k in out:
        out[k] = out[k][:limit]
    return out


def lookup_block(conn, text: str) -> str:
    """lookup 结果 → 注入 prompt 的紧凑文本；无命中返回空串。"""
    hits = lookup(conn, text)
    lines = []
    for ins in hits["insurer"]:
        lines.append("- 保司口语命中：" + ins["alias"] + " → " + ins["full_name"])
    for sc in hits["scene"]:
        lines.append("- 场景命中：" + sc["colloquial"] + "：" + sc["guidance"])
    for cv in hits["coverage"]:
        lines.append("- 险种口语命中：" + cv["colloquial"] + " = " + cv["standard"])
    for fu in hits["followup"][:4]:
        lines.append("- 追问参考：" + fu["standard"] + "；" + fu["note"])
    return "\n".join(lines)


def field_rules_all(conn) -> list[dict]:
    """Sheet3 全量字段规则（分组/必填/说明/常见说法）。"""
    out = []
    for r in dbmod.qa(conn, "SELECT rule_key,content FROM field_rules ORDER BY id"):
        try:
            out.append(json.loads(r["content"]))
        except Exception:
            out.append({"field": r["rule_key"]})
    return out


def field_rules_block(conn) -> str:
    lines = ["【出单必收字段】"]
    for f in field_rules_all(conn):
        line = "- [" + f.get("group", "") + "] " + f.get("field", "") + "（" + f.get("required", "") + "）"
        if f.get("note"):
            line += "：" + f["note"]
        lines.append(line)
    return "\n".join(lines)


def cp_scripts(conn, keywords: str = "", limit: int = 4) -> list[dict]:
    """Sheet6 话术条目。keywords 空→前 limit 条；否则在意图/问法/回答里做包含匹配计分。"""
    rows = [dict(r) for r in dbmod.qa(conn, "SELECT * FROM scripts_cp ORDER BY id")]
    if keywords:
        kws = [k for k in keywords.replace("，", " ").replace(",", " ").split() if k]
        scored = []
        for r in rows:
            blob = (str(r.get("intent", "")) + str(r.get("ask", "")) + str(r.get("std_answer", ""))).lower()
            score = sum(1 for k in kws if k.lower() in blob)
            if score:
                scored.append((score, r))
        scored.sort(key=lambda x: -x[0])
        rows = [r for _, r in scored]
    return rows[:limit]


def cp_block(conn, keywords: str = "") -> str:
    """cp_scripts → prompt 文本（含禁止回答/转人工条件，契约 7.4）。"""
    lines = []
    for r in cp_scripts(conn, keywords):
        lines.append("[" + r["cp_id"] + "] " + r["intent"])
        lines.append("  标准回答：" + r["std_answer"])
        if r.get("forbidden"):
            lines.append("  禁止：" + r["forbidden"])
        if r.get("handoff_cond"):
            lines.append("  转人工条件：" + r["handoff_cond"])
    return "\n".join(lines)
