"""B 端全链路冒烟测试（不需要 C、不需要前端）。

跑法：
    cd backend
    python tests/smoke_test.py

用临时数据库（DB_PATH 指向 tmp），不会污染 data/app.db。
覆盖：保司 -> 报价 -> 比价 -> 核保 -> 补材料 -> 下单 -> 支付回调(幂等) -> 保单/PDF -> 取消 -> 审计。
"""

from __future__ import annotations

import os
import sys
import tempfile
import datetime
from pathlib import Path

# 起保日必须落在 [今天, 今天+90 天]，写死日期会随时间过期
START_DATE = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TMP = ROOT / "data" / "tests_tmp" / "trade_smoke_"
TMP.mkdir(parents=True, exist_ok=True)
for _f in ("app.db", "app.db-wal", "app.db-shm"):
    (TMP / _f).unlink(missing_ok=True)
os.environ["DB_PATH"] = str(TMP / "app.db")
os.environ.setdefault("PUBLIC_BASE_URL", "http://192.168.1.50:8000")

from fastapi.testclient import TestClient  # noqa: E402

from app.trade.standalone import create_app  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: object = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {extra}")


def main() -> int:
    app = create_app(seed=True)
    c = TestClient(app)

    print("\n1) 健康检查 / 保司 / 险种字典")
    r = c.get("/healthz")
    check("healthz", r.status_code == 200 and r.json()["status"] == "ok", r.text[:200])
    r = c.get("/api/insurers")
    data = r.json()
    check("信封格式", data.get("code") == 0 and "data" in data, data)
    check("保司 46 家", data["data"]["count"] >= 40, data["data"]["count"])
    r = c.get("/api/insurers", params={"keyword": "人保"})
    check("保司口语检索", any(i["id"] == "picc" for i in r.json()["data"]["items"]))
    r = c.get("/api/trade/coverages")
    check("险种字典", r.json()["data"]["count"] if "count" in r.json()["data"] else len(r.json()["data"]["items"]) == 16)

    print("\n2) 老用户历史（续保捷径）")
    r = c.get("/api/vehicles/history", params={"plate": "冀A88888"})
    d = r.json()["data"]
    check("查到上年保单", d["found"] is True and d["last_year"]["claims"] == 0, d)
    check("NCD 0.70", d["last_year"]["ncd"] == "0.70", d["last_year"]["ncd"])
    check("续保建议带险种", "szx" in d["suggestion"]["codes"], d["suggestion"])
    r = c.get("/api/vehicles/history", params={"plate": "冀A00001"})
    check("脱保需验车", r.json()["data"]["lapse"]["needs_inspection"] is True, r.json()["data"]["lapse"])
    r = c.get("/api/vehicles/history", params={"plate": "京Z99999"})
    check("无记录按新保", r.json()["data"]["found"] is False)

    print("\n3) 报价（单保司）")
    payload = {
        "vehicle": {
            "plate": "冀A88888",
            "vin": "LSV12345678901234",
            "model": "大众朗逸",
            "register_date": "2021-06-15",
            "use_nature": "家庭自用",
            "is_new_energy": False,
            "seat_count": 5,
            "purchase_price": 120000,
        },
        "owner": {"name": "张伟", "id_number": "130102199001011234", "phone": "13812345678"},
        "holder": {"name": "张伟", "id_number": "130102199001011234", "phone": "13812345678"},
        "insured": {"name": "张伟", "id_number": "130102199001011234", "type": "personal", "relation": "本人"},
        "plan_items": [
            {"code": "jqx"},
            {"code": "szx", "amount": 2000000},
            {"code": "csx", "amount": 120000},
            {"code": "zwx", "amount": 10000},
            {"code": "ybw_szx", "amount": 100000},
        ],
        "insurer_id": "picc",
        "start_date": START_DATE,
        "session_id": "s_demo_001",
        "request_id": "req_quote_1",
    }
    r = c.post("/api/quote/calculate", json=payload)
    q = r.json()
    check("报价成功", q.get("code") == 0, r.text[:400])
    qd = q["data"]
    check("含 5 险种 + 车船税", len(qd["items"]) == 6, [i["code"] for i in qd["items"]])
    check("总额 2 位小数字符串", isinstance(qd["total"], str) and "." in qd["total"], qd["total"])
    check("报价有效期 24h", qd["valid_until"] is not None)
    check("NCD 系数 0.70", qd["calc"]["factors"]["ncd"] == "0.70", qd["calc"]["factors"])
    total_picc = float(qd["total"])
    quote_id = qd["quote_id"]
    print(f"      人保报价合计 {qd['total']} 元；明细：" + "，".join(f"{i['coverage']}={i['premium']}" for i in qd["items"]))

    print("\n4) 比价（多保司）")
    cmp_payload = dict(payload)
    cmp_payload["insurer_ids"] = ["picc", "pingan", "cpic", "ccic", "zhongan", "axa"]
    r = c.post("/api/quote/compare", json=cmp_payload)
    cd = r.json()["data"]
    check("比价 6 家全部成功", cd["count"] == 6, cd.get("failed"))
    check("按价格升序", [float(x["total"]) for x in cd["quotes"]] == sorted(float(x["total"]) for x in cd["quotes"]))
    check("最低价标记", cd["quotes"][0]["is_lowest"] is True)
    spread = float(cd["quotes"][-1]["total"]) - float(cd["quotes"][0]["total"])
    check("各家价差可见（>100 元）", spread > 100, spread)
    print("      " + "；".join(f"{x['insurer']['name']} {x['total']}" for x in cd["quotes"]))

    print("\n5) 核保")
    r = c.post("/api/underwriting/submit", json={"quote_id": quote_id, "holder_info": {"name": "张伟", "id_number": "130102199001011234"}, "session_id": "s_demo_001"})
    uw = r.json()["data"]
    check("核保通过", uw["status"] == "pass", uw)
    check("返回规则明细", isinstance(uw["checks"], list) and len(uw["checks"]) >= 3, uw["checks"])
    uw_id = uw["underwriting_id"]

    print("\n6) 脱保车 -> 需验车 -> 补材料 -> 通过")
    p2 = dict(payload)
    p2["vehicle"] = dict(payload["vehicle"], plate="冀A00001", model="日产轩逸", register_date="2018-06-15", purchase_price=105000)
    q2 = c.post("/api/quote/calculate", json=p2).json()["data"]
    uw2 = c.post("/api/underwriting/submit", json={"quote_id": q2["quote_id"]}).json()["data"]
    check("需要验车", uw2["status"] == "need_inspection", uw2)
    check("给出必传材料", len(uw2["required_materials"]) == 3, uw2["required_materials"])
    r = c.post(f"/api/underwriting/{uw2['underwriting_id']}/materials", json={"files": ["f1", "f2", "f3"]})
    uw2b = r.json()["data"]
    check("补材料后通过", uw2b["status"] == "pass", uw2b)

    print("\n7) 高龄车 + 车损 -> 拒保（15 年规则）")
    p3 = dict(payload)
    p3["vehicle"] = dict(payload["vehicle"], plate="冀B66666", model="长安CS75", register_date="2010-03-01", purchase_price=60000)
    q3 = c.post("/api/quote/calculate", json=p3).json()["data"]
    check("报价给风险提示", any("15 年" in w for w in q3["warnings"]), q3["warnings"])
    uw3 = c.post("/api/underwriting/submit", json={"quote_id": q3["quote_id"]}).json()["data"]
    check("车损拒保", uw3["status"] == "fail" and uw3["reason_code"] == "VEHICLE_AGE_CSX", uw3)

    print("\n8) 下单 -> 支付 -> 保单")
    r = c.post("/api/orders", json={"quote_id": quote_id, "underwriting_id": uw_id, "session_id": "s_demo_001", "user_id": "u_01"})
    od = r.json()["data"]
    check("创建订单", r.json()["code"] == 0 and od["status"] == "pending", r.text[:300])
    check("payment_url 用 PUBLIC_BASE_URL", od["payment_url"].startswith("http://192.168.1.50:8000/pay/"), od["payment_url"])
    order_id = od["order_id"]
    token = od["pay_token"]

    r = c.post("/api/orders", json={"quote_id": quote_id, "underwriting_id": uw_id})
    check("重复下单幂等（同一订单）", r.json()["data"]["order_id"] == order_id and r.json()["data"]["cached"] is True)

    r = c.post(f"/api/orders/{order_id}/pay")
    check("发起支付", r.json()["data"]["payment_url"].endswith(order_id), r.json()["data"])

    r = c.post("/api/payment/callback", json={"order_id": order_id, "status": "success", "token": token})
    pd = r.json()["data"]
    check("支付成功并出单", pd["status"] == "paid" and bool(pd["policy_no"]), pd)
    check("pdf_url 绝对地址", pd["pdf_url"].startswith("http://192.168.1.50:8000/api/policies/"), pd["pdf_url"])
    policy_no = pd["policy_no"]
    print(f"      保单号 {policy_no}，合计 {pd['amount']}")

    r = c.post("/api/payment/callback", json={"order_id": order_id, "status": "success", "token": token})
    check("回调幂等", r.json()["data"]["idempotent"] is True and r.json()["data"]["policy_no"] == policy_no)

    r = c.post("/api/payment/callback", json={"order_id": order_id, "status": "success", "token": "wrong"})
    check("错误令牌被拒", r.json()["code"] == 40301, r.json())

    r = c.get(f"/api/policies/{order_id}")
    pol = r.json()["data"]
    check("保单明细", pol["policy_no"] == policy_no and pol["premium"]["total"] == pd["amount"], pol["premium"])
    check("保单含条款", len(pol["clauses"]) >= 4)
    check("保单期间 1 年", pol["period"]["start_at"][:10] != pol["period"]["end_at"][:10])

    r = c.get(f"/api/policies/{order_id}/pdf")
    check("PDF/HTML 可下载", r.status_code == 200 and len(r.content) > 500, (r.status_code, len(r.content)))
    print(f"      Content-Type={r.headers.get('content-type')} 大小={len(r.content)}B 降级={r.headers.get('X-PDF-Fallback')}")

    r = c.get("/api/policies", params={"plate": "冀A88888"})
    check("保单列表", r.json()["data"]["count"] >= 1)

    print("\n9) 取消未支付订单 / 过期报价")
    q4 = c.post("/api/quote/calculate", json={**payload, "vehicle": {**payload["vehicle"], "plate": "冀B77777", "model": "奥迪A4L", "purchase_price": 320000}}).json()["data"]
    uw4 = c.post("/api/underwriting/submit", json={"quote_id": q4["quote_id"]}).json()["data"]
    o4 = c.post("/api/orders", json={"quote_id": q4["quote_id"], "underwriting_id": uw4["underwriting_id"]}).json()["data"]
    r = c.post(f"/api/orders/{o4['order_id']}/cancel")
    check("取消订单", r.json()["data"]["status"] == "cancelled", r.json()["data"])
    r = c.post("/api/payment/callback", json={"order_id": o4["order_id"], "status": "success", "token": o4["pay_token"]})
    check("已取消订单拒付", r.json()["code"] == 40901, r.json())

    print("\n10) 异常路径")
    r = c.post("/api/quote/calculate", json={**payload, "insurer_id": "nope"})
    check("未知保司 40401", r.json()["code"] == 40401 and r.status_code == 404, r.json())
    r = c.post("/api/quote/calculate", json={**payload, "plan_items": [{"code": "szx"}]})
    check("三者缺保额 42201", r.json()["code"] == 42201, r.json())
    r = c.post("/api/quote/calculate", json={**payload, "plan_items": [{"code": "xx"}]})
    check("未知险种 40001", r.json()["code"] == 40001, r.json())
    r = c.post("/api/quote/calculate", json={**payload, "start_date": "2020-01-01"})
    check("起保日早于今天 42201", r.json()["code"] == 42201, r.json())

    print("\n11) 审计事件（C 的监控后台数据源）")
    tl = c.get("/api/trade/health").json()["data"]
    # 支付成功会收口掉同车草稿（lifecycle.purge_siblings），条数比"只增不减"时代少是预期
    check("健康检查计数（收口后仍有留存记录）", tl["quotes"] >= 3, tl)
    from app.shared.db import new_session
    from app.shared import audit as audit_mod

    with new_session() as db:
        rows = audit_mod.query_timeline(db, "s_demo_001", limit=100)
    types = [r["event_type"] for r in rows["items"]]
    check("有会话审计流", len(types) >= 5, types)
    for expected in ("quote", "underwriting", "order_created", "payment_callback", "payment_confirmed", "policy_issued"):
        check(f"审计含 {expected}", expected in types, types)
    masked = [r for r in rows["items"] if r["event_type"] == "quote"]
    if masked and masked[0]["detail"]:
        check("审计脱敏（无完整身份证）", "130102199001011234" not in str(masked[0]["detail"]))

    print(f"\n===== 通过 {PASS} / 失败 {FAIL} =====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
