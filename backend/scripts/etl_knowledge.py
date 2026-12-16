"""知识库 ETL（契约 10 节）：3.业务员出单知识库.xlsx 七 sheet → SQLite 五表。
幂等：全量清空重灌。用法：python scripts/etl_knowledge.py [xlsx路径]
映射：
  Sheet0 险种口语速查(37) -> knowledge_terms category=coverage   [常驻 system prompt]
  Sheet1 保司口语映射(48) -> insurers_alias                       [关键词检索注入]
  Sheet2 场景口语(35)     -> scenes                               [关键词检索注入]
  Sheet3 出单必收字段(60) -> field_rules(content=JSON)            [字段校验 schema]
  Sheet4 典型场景追问(81) -> knowledge_terms category=followup    [关键词检索注入]
  Sheet5 收集规则(25)     -> knowledge_terms category=collect_rule[常驻 system prompt]
  Sheet6 话术条目模板(27) -> scripts_cp                           [标准问答对+禁止回答]
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import openpyxl

from app.shared import db as dbmod

DEFAULT_XLSX = Path(__file__).resolve().parents[2] / "3.业务员出单知识库.xlsx"


def s(v) -> str:
    """单元格 → 干净字符串（压平换行、去首尾空白）。"""
    if v is None:
        return ""
    return str(v).replace("\n", " ").replace("\r", " ").strip()


def rows(ws):
    for r in ws.iter_rows(min_row=2, values_only=True):
        if all(v is None or s(v) == "" for v in r):
            continue
        yield [s(v) for v in r]


def main() -> int:
    xlsx = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_XLSX
    if not xlsx.exists():
        print("xlsx not found:", xlsx)
        return 1
    wb = openpyxl.load_workbook(xlsx, data_only=True)
    dbmod.init_db()
    conn = dbmod.connect()
    counts = {}
    try:
        for t in ("knowledge_terms", "insurers_alias", "scenes", "field_rules", "scripts_cp"):
            conn.execute("DELETE FROM " + t)

        # Sheet0 险种口语速查: 业务员口语/标准含义/对应险种组合/还需确认什么
        n = 0
        for c in rows(wb["险种口语速查"]):
            c += [""] * (4 - len(c))
            std = c[1] + ("（组合：" + c[2] + "）" if c[2] else "")
            conn.execute("INSERT INTO knowledge_terms(category,colloquial,standard,note) VALUES('coverage',?,?,?)",
                         (c[0], std, c[3]))
            n += 1
        counts["coverage"] = n

        # Sheet5 收集规则: #/规则
        n = 0
        for c in rows(wb["收集规则"]):
            c += [""] * (2 - len(c))
            conn.execute("INSERT INTO knowledge_terms(category,colloquial,standard,note) VALUES('collect_rule',?,?,?)",
                         ("规则" + c[0], c[1], ""))
            n += 1
        counts["collect_rule"] = n

        # Sheet4 典型场景追问: 业务员原话/已获得/缺的必收项/智能体追问示例
        n = 0
        for c in rows(wb["典型场景追问"]):
            c += [""] * (4 - len(c))
            conn.execute("INSERT INTO knowledge_terms(category,colloquial,standard,note) VALUES('followup',?,?,?)",
                         (c[0], "缺项：" + c[2], "追问话术：" + c[3]))
            n += 1
        counts["followup"] = n

        # Sheet1 保司口语映射: 口语/保司/备注
        n = 0
        for c in rows(wb["保司口语映射"]):
            c += [""] * (3 - len(c))
            if not c[0] or not c[1]:
                continue
            conn.execute("INSERT INTO insurers_alias(alias,full_name) VALUES(?,?)", (c[0], c[1]))
            n += 1
        counts["insurers_alias"] = n

        # Sheet2 场景口语: 口语/含义
        n = 0
        for c in rows(wb["场景口语"]):
            c += [""] * (2 - len(c))
            if not c[0]:
                continue
            conn.execute("INSERT INTO scenes(scene_key,colloquial,guidance) VALUES(?,?,?)",
                         ("sc" + str(n + 1).zfill(2), c[0], c[1]))
            n += 1
        counts["scenes"] = n

        # Sheet3 出单必收字段: 分组/#/字段/必填/说明/业务员常见说法（分组列可能只在组首行出现，向下填充）
        n = 0
        group = ""
        for c in rows(wb["出单必收字段"]):
            c += [""] * (6 - len(c))
            if c[0]:
                group = c[0]
            if not c[2]:
                continue
            content = json.dumps({"group": group, "field": c[2], "required": c[3],
                                  "note": c[4], "colloquial": c[5]}, ensure_ascii=False)
            conn.execute("INSERT INTO field_rules(rule_key,content) VALUES(?,?)", (c[2], content))
            n += 1
        counts["field_rules"] = n

        # Sheet6 话术条目模板: 16列 → scripts_cp（次要列并入主列，全量信息不丢）
        n = 0
        for c in rows(wb["话术条目模板"]):
            c += [""] * (16 - len(c))
            if not c[0]:
                continue
            std = c[8] + ("｜可转客户口径：" + c[9] if c[9] and c[9] != "无" else "")
            followup = c[7] + ("（所需信息：" + c[6] + "）" if c[6] else "")
            intent = c[1] + "｜分类:" + c[2] + "｜险种:" + c[4]
            conn.execute(
                "INSERT INTO scripts_cp(cp_id,intent,secrecy,ask,followup,std_answer,forbidden,handoff_cond,adversarial)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (c[0], intent, c[3], c[5], followup, std, c[11], c[12], c[13]))
            n += 1
        counts["scripts_cp"] = n

        conn.commit()
    finally:
        conn.close()

    print("ETL OK:", xlsx.name)
    for k in counts:
        print("  {:16s} {} rows".format(k, counts[k]))
    print("  total", sum(counts.values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
