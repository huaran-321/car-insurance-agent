"""C 视角的接入测试：假装我是 C，用 install() 三行把 B 接进来，然后验收。

跑法：
    cd backend
    python tests/test_c_install.py

覆盖：
    1. install() 幂等（调两次不重复挂路由）、报告字段
    2. 信封一致（裸 dict -> {code,msg,data}，不双包）
    3. 错误码（起保日超范围 42201 / 险种代码非法 40001 / 资源不存在 40401）
    4. 8 个 LLM 工具全部可调，且 run_tool 永不抛异常
    5. TradeClient 解信封 + 错误映射（用 MockTransport，不打真实网络）
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import datetime
from pathlib import Path

# 起保日必须落在 [今天, 今天+90 天]，写死日期会随时间过期
START_DATE = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TMP = ROOT / "data" / "tests_tmp" / "c_install_"
TMP.mkdir(parents=True, exist_ok=True)
for _f in ("app.db", "app.db-wal", "app.db-shm"):
    (TMP / _f).unlink(missing_ok=True)
os.environ["DB_PATH"] = str(TMP / "app.db")
os.environ.setdefault("PUBLIC_BASE_URL", "http://192.168.1.50:8000")

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.trade import TOOL_NAMES, install, run_tool, sample_main_app, uninstall  # noqa: E402
from app.shared.envelope import BizError  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  [OK]   {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name} {extra}")


VEHICLE = {
    "plate": "冀A88888",
    "model": "大众朗逸",
    "register_date": "2021-06-15",
    "seat_count": 5,
    "purchase_price": 120000,
    "displacement": 16,
}
PLAN = [{"code": "jqx"}, {"code": "szx", "amount": 2000000}, {"code": "csx"}]
QUOTE_BODY = {
    "vehicle": VEHICLE,
    "holder": {"name": "张伟", "id_number": "130102199001011234", "phone": "13812345678"},
    "plan_items": PLAN,
    "insurer_id": "picc",
    "start_date": START_DATE,
    "session_id": "s_c_install",
}


def main() -> int:
    print("1) install()：C 的 main.py 只写一句")
    app = sample_main_app(seed=True)
    report = app.state.trade_installed
    check("返回接入报告", report.get("installed") is True, str(report))
    check("挂了 22 个业务路由", report.get("router") == 22, str(report.get("router")))
    check("建了 11 张交易域表", report.get("tables") == 11, str(report.get("tables")))
    check("信封已切换到 EnvelopeRoute", report.get("envelope") == "switched", str(report.get("envelope")))
    check("种子已灌（46 保司）", (report.get("seed") or {}).get("insurers") == 46, str(report.get("seed")))

    routes_before = len(app.routes)
    again = install(app, seed=True)
    check("重复调用幂等（标记 reused）", again.get("reused") is True)
    check("重复调用不重复挂路由", len(app.routes) == routes_before, f"{routes_before} -> {len(app.routes)}")

    c = TestClient(app)

    print("2) 信封：裸 dict 自动包成 {code,msg,data}，且不双包")
    r = c.get("/api/insurers")
    body = r.json()
    check("HTTP 200", r.status_code == 200)
    check("code=0", body.get("code") == 0)
    check("data 里没有嵌套 data.data", "data" not in (body.get("data") or {}))
    items = (body.get("data") or {}).get("items") or []
    check("46 家保司", len(items) == 46, str(len(items)))

    print("3) 错误码：业务失败也是信封，不是纯文本 500")
    bad_date = c.post("/api/quote/calculate", json={**QUOTE_BODY, "start_date": "2020-01-01"})
    check("过期起保日 HTTP 422", bad_date.status_code == 422, str(bad_date.status_code))
    check("过期起保日 code=42201", bad_date.json().get("code") == 42201, bad_date.text[:120])
    bad_code = c.post("/api/quote/calculate", json={**QUOTE_BODY, "plan_items": [{"code": "xxx"}]})
    check("非法险种 code=40001", bad_code.json().get("code") == 40001, bad_code.text[:120])
    missing = c.get("/api/quotes/q_not_exist")
    check("报价不存在 code=40401", missing.json().get("code") == 40401, missing.text[:120])
    no_uw = c.post("/api/orders", json={"quote_id": "q_not_exist"})
    check("下单引用不存在报价 code=40401", no_uw.json().get("code") == 40401, no_uw.text[:120])

    print("4) 自检 /healthz 带上交易域状态")
    hz = c.get("/healthz").json()
    trade = (hz.get("data") or hz).get("trade") or {}
    check("ready=True", trade.get("ready") is True, str(trade))
    check("无缺表", trade.get("missing") == [], str(trade.get("missing")))

    print("5) LLM 工具层：8 个工具，run_tool 永不抛异常")
    check("工具数量 8", len(TOOL_NAMES) == 8, str(TOOL_NAMES))
    unknown = run_tool("no_such_tool", {})
    check("未知工具返回 ok=False 而不是抛错", unknown.get("ok") is False and unknown.get("code") == 40001)
    bad_json = run_tool("query_last_year_plan", "{not json")
    check("参数不是 JSON 也兜住", bad_json.get("ok") is False and bad_json.get("code") == 40001)

    hist = run_tool("query_last_year_plan", {"plate": "冀A88888"}, session_id="s_c_install")
    check("查去年保单 ok", hist.get("ok") is True, str(hist)[:150])
    check("命中演示车牌", (hist.get("data") or {}).get("found") is True)

    cmp_ = run_tool(
        "compare_plans",
        {"vehicle": VEHICLE, "plan_items": PLAN, "start_date": START_DATE},
        session_id="s_c_install",
    )
    check("比价 ok", cmp_.get("ok") is True, str(cmp_)[:150])
    quotes = (cmp_.get("data") or {}).get("quotes") or []
    check("比价返回 ≥2 家且按价升序",
          len(quotes) >= 2 and float(quotes[0]["total"]) <= float(quotes[-1]["total"]),
          str([q["total"] for q in quotes]))

    q = run_tool("request_quote", QUOTE_BODY, session_id="s_c_install")
    check("正式报价 ok", q.get("ok") is True, str(q)[:150])
    qd = q.get("data") or {}
    check("报价带 quote_id 与 items", bool(qd.get("quote_id")) and len(qd.get("items") or []) >= 3)
    check("报价带系数解释（给模型说人话用）", bool(qd.get("factors")) and bool(qd.get("notes")))

    uw = run_tool("submit_underwriting", {"quote_id": qd.get("quote_id")}, session_id="s_c_install")
    check("核保 ok", uw.get("ok") is True, str(uw)[:150])
    uw_d = uw.get("data") or {}
    check("核保 status 三态之一", uw_d.get("status") in {"pass", "need_inspection", "fail"}, str(uw_d.get("status")))
    check("核保带逐条 checks", bool(uw_d.get("checks")))

    uw_get = run_tool("get_underwriting", {"underwriting_id": uw_d.get("underwriting_id")})
    check("按 id 查核保 ok", uw_get.get("ok") is True)

    order = run_tool(
        "create_order",
        {"quote_id": qd.get("quote_id"), "underwriting_id": uw_d.get("underwriting_id")},
        session_id="s_c_install",
    )
    check("下单 ok", order.get("ok") is True, str(order)[:150])
    od = order.get("data") or {}
    check("下单返回 payment_url 给前端", bool(od.get("payment_url")))

    again_order = run_tool("create_order", {"quote_id": qd.get("quote_id")}, session_id="s_c_install")
    check("同报价重复下单返回同一单（锁价）",
          (again_order.get("data") or {}).get("order_id") == od.get("order_id"))

    st = run_tool("get_order_status", {"order_id": od.get("order_id")})
    check("查订单状态 pending", (st.get("data") or {}).get("status") == "pending", str(st)[:150])

    paid = c.post(
        "/api/payment/callback",
        json={"order_id": od.get("order_id"), "status": "success", "token": od.get("pay_token")},
    ).json()
    check("支付回调出单", paid.get("code") == 0 and paid["data"].get("status") == "paid", paid.get("msg", ""))

    pol = run_tool("get_policy", {"order_id": od.get("order_id")})
    check("工具查保单 ok", pol.get("ok") is True, str(pol)[:150])
    check("保单带 policy_no 与 pdf_url", bool((pol.get("data") or {}).get("policy_no")) and bool((pol.get("data") or {}).get("pdf_url")))

    print("6) TradeClient：解信封 + 错误映射（MockTransport，不联网）")
    from app.trade import TradeClient

    def ok_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 0, "msg": "ok", "data": {"total": "3500.23"}})

    def err_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"code": 42201, "msg": "起保日不能早于今天（CP-026）", "data": None})

    def boom_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with TradeClient("http://b.local", transport=httpx.MockTransport(ok_handler)) as cli:
        out = cli.post("/api/quote/calculate", {"x": 1})
        check("客户端解信封直接给 data", out == {"total": "3500.23"}, str(out))

    with TradeClient("http://b.local", transport=httpx.MockTransport(err_handler)) as cli:
        try:
            cli.post("/api/quote/calculate", {"x": 1})
            check("业务错误抛 BizError", False, "没抛")
        except BizError as exc:
            check("业务错误抛 BizError 且 code 一致", exc.code == 42201, str(exc.code))

    with TradeClient("http://b.local", transport=httpx.MockTransport(boom_handler)) as cli:
        try:
            cli.health()
            check("连不上抛 BizError(50201)", False, "没抛")
        except BizError as exc:
            check("连不上抛 BizError(50201)", exc.code == 50201, str(exc.code))

    print("7) 比价入参：不选保司也能比价（单家报价仍必须选）")
    cmp_body = {
        "vehicle": VEHICLE,
        "plan_items": PLAN,
        "start_date": START_DATE,
        "session_id": "s_c_install_cmp",
    }
    no_ins = c.post("/api/quote/compare", json=cmp_body)
    check("比价不传 insurer_id 也能成功", no_ins.status_code == 200, no_ins.text[:120])
    cmp_data = no_ins.json().get("data") or {}
    check("比价默认 6 家", cmp_data.get("count") == 6, str(cmp_data.get("count")))
    check("比价给出最低价", bool((cmp_data.get("lowest") or {}).get("total")), str(cmp_data.get("lowest")))

    with_ins = c.post("/api/quote/compare", json={**cmp_body, "insurer_id": "picc"})
    check(
        "旧调用方传 insurer_id 仍可用且不改变结果",
        with_ins.status_code == 200 and (with_ins.json().get("data") or {}).get("count") == 6,
        with_ins.text[:120],
    )

    calc_no_ins = c.post("/api/quote/calculate", json=cmp_body)
    check(
        "单家报价不传保司仍报 40001（这条不能放宽）",
        calc_no_ins.json().get("code") == 40001,
        calc_no_ins.text[:120],
    )

    t_cmp = run_tool(
        "compare_plans",
        {"vehicle": VEHICLE, "plan_items": PLAN, "start_date": START_DATE},
        session_id="s_c_install_cmp",
    )
    check(
        "工具 compare_plans 不再需要塞假保司",
        t_cmp.get("ok") is True and ((t_cmp.get("data") or {}).get("count") == 6),
        json.dumps(t_cmp, ensure_ascii=False)[:160],
    )

    print("8) uninstall()：测试完能干净摘掉")
    uninstall(app)
    check("路由已摘除", len(app.routes) < routes_before, f"{routes_before} -> {len(app.routes)}")

    print(f"\n===== 通过 {PASS} / 失败 {FAIL} =====")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
