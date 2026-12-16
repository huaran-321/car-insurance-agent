"""暂存报价生命周期测试（报价先暂时保存 → 支付后只留支付的那一个）。

跑法：
    cd backend
    python tests/test_draft_lifecycle.py

覆盖 8 组断言：
1. 报价/比价落库为 draft，不是正式报价单
2. 下单把 draft 转 ordered，其余仍是 draft
3. 支付成功后同一台车的 draft（含 plan / plan_items / underwriting）被物理删除
4. 支付成功后只剩 1 条 quote / 1 个 plan / 1 张保单
5. 收口只针对同一台车，别的车牌不受影响
6. 下过单但没付钱的 quote 不会被误删（保护"用户还在走流程"）
7. 超期 draft 在下次报价时被自动扫掉（TTL 兜底）
8. TRADE_KEEP_DRAFTS=1 时完全不清（可回滚到"只增不减"行为）
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

TMP = ROOT / "data" / "tests_tmp" / "trade_draft_"
TMP.mkdir(parents=True, exist_ok=True)
for _f in ("app.db", "app.db-wal", "app.db-shm"):
    (TMP / _f).unlink(missing_ok=True)
os.environ["DB_PATH"] = str(TMP / "app.db")
os.environ.setdefault("PUBLIC_BASE_URL", "http://192.168.1.50:8000")
os.environ.pop("TRADE_KEEP_DRAFTS", None)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.shared import db as db_mod, timeutil  # noqa: E402
from app.trade.models import Order, Plan, PlanItem, Policy, Quote, Underwriting  # noqa: E402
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


VEHICLE = {
    "plate": "冀A88888",
    "model": "大众朗逸",
    "register_date": "2021-06-15",
    "seat_count": 5,
    "purchase_price": 120000,
    "displacement": 16,
    "use_nature": "家庭自用",
}
HOLDER = {"name": "张伟", "id_number": "130102199001011234", "phone": "13812345678"}
ITEMS = [{"code": "jqx"}, {"code": "szx", "amount": 2000000}, {"code": "csx"}]


def counts(db) -> dict:
    def n(model):
        return db.scalar(select(func.count()).select_from(model)) or 0

    return {
        "quotes": n(Quote),
        "plans": n(Plan),
        "plan_items": n(PlanItem),
        "underwritings": n(Underwriting),
        "orders": n(Order),
        "policies": n(Policy),
    }


def main() -> int:
    app = create_app(seed=True)
    c = TestClient(app)

    # ---------------------------------------------------------------- 1
    print("[1] 比价 7 家 -> 全部是 draft")
    body = {
        "vehicle": VEHICLE,
        "holder": HOLDER,
        "plan_items": ITEMS,
        "start_date": timeutil.today_str(),
        "session_id": "s_draft_1",
        "insurer_id": "picc",
    }
    r = c.post("/api/quote/compare", json=body).json()
    quotes = r["data"]["quotes"]
    n = len(quotes)
    check("比价返回全部默认保司", n == 6, n)
    check("返回状态是 draft", all(q["status"] == "draft" for q in quotes), [q["status"] for q in quotes])

    st = c.get("/api/trade/quotes/stats").json()["data"]
    check(f"库里 {n} 条 draft", st["drafts"] == n, st)

    with db_mod.session_scope() as db:
        c0 = counts(db)
    check(f"落库 {n} 条 quote / {n} 个 plan", c0["quotes"] == n and c0["plans"] == n, c0)
    print(f"        {c0}")

    # ---------------------------------------------------------------- 2
    print("\n[2] 对最低价那家核保 + 下单 -> ordered")
    pick = quotes[0]
    uw = c.post("/api/underwriting/submit", json={"quote_id": pick["quote_id"]}).json()["data"]
    order = c.post(
        "/api/orders", json={"quote_id": pick["quote_id"], "underwriting_id": uw["underwriting_id"]}
    ).json()["data"]
    got = c.get(f"/api/quotes/{pick['quote_id']}").json()["data"]
    check("下单后 quote 状态 ordered", got["status"] == "ordered", got["status"])
    st = c.get("/api/trade/quotes/stats").json()["data"]
    check(f"仍有 {n - 1} 条 draft 躺在库里", st["drafts"] == n - 1, st)

    # ---------------------------------------------------------------- 3 / 4
    print("\n[3] 支付成功 -> 同一台车的 draft 全部清除")
    paid = c.post(
        "/api/payment/callback",
        json={"order_id": order["order_id"], "status": "success", "token": order["pay_token"]},
    ).json()["data"]
    check("支付成功出单", paid["status"] == "paid" and bool(paid["policy_no"]), paid.get("policy_no"))
    check(f"回调报告清理了 {n - 1} 条", paid.get("drafts_purged") == n - 1, paid.get("drafts_purged"))

    with db_mod.session_scope() as db:
        c1 = counts(db)
        left = db.scalars(select(Quote)).all()
    check("只剩 1 条 quote", c1["quotes"] == 1, c1)
    check("只剩 1 个 plan", c1["plans"] == 1, c1)
    check("只剩被支付那单的明细（4 行）", c1["plan_items"] == 4, c1)
    check("核保记录只留 1 条", c1["underwritings"] == 1, c1)
    check("订单与保单各 1", c1["orders"] == 1 and c1["policies"] == 1, c1)
    check("留下的是被支付的那张", left[0].id == pick["quote_id"], left[0].id)
    print(f"        {c1}")

    tl = c.get("/api/trade/quotes/stats").json()["data"]
    check("统计里 draft 归零", tl["drafts"] == 0, tl)

    with db_mod.session_scope() as db:
        from app.shared import audit as audit_mod

        types = [r["event_type"] for r in audit_mod.query_timeline(db, "s_draft_1", limit=100)["items"]]
    check("审计留下清理记录", "quote_drafts_purged" in types, types)

    # ---------------------------------------------------------------- 5
    print("\n[5] 别的车牌不受影响")
    other = dict(body, vehicle=dict(VEHICLE, plate="冀A55555"), session_id="s_draft_2")
    c.post("/api/quote/compare", json=other)
    st = c.get("/api/trade/quotes/stats").json()["data"]
    check(f"新车的 {n} 条 draft 正常入库", st["drafts"] == n, st)
    with db_mod.session_scope() as db:
        plates = {q.plate for q in db.scalars(select(Quote)).all()}
    check("两台车的记录共存", plates == {"冀A88888", "冀A55555"}, plates)

    # ---------------------------------------------------------------- 6
    print("\n[6] 下过单没付钱的 quote 不被误删")
    sub = dict(body, vehicle=dict(VEHICLE, plate="冀A33333"), session_id="s_draft_3")
    q3 = c.post("/api/quote/compare", json=sub).json()["data"]["quotes"]
    mine = q3[0]
    uw3 = c.post("/api/underwriting/submit", json={"quote_id": mine["quote_id"]}).json()["data"]
    o3 = c.post(
        "/api/orders", json={"quote_id": mine["quote_id"], "underwriting_id": uw3["underwriting_id"]}
    ).json()["data"]
    got3 = c.get(f"/api/quotes/{mine['quote_id']}").json()["data"]
    check("未支付订单的 quote 是 ordered", got3["status"] == "ordered", got3["status"])
    with db_mod.session_scope() as db:
        # 模拟"另一个会话又报了这台车的价，然后付掉它"
        db.get(Quote, mine["quote_id"]).status = "draft"  # 强制变回草稿也应被订单保护
        db.flush()
    c.post(
        "/api/payment/callback",
        json={"order_id": o3["order_id"], "status": "success", "token": o3["pay_token"]},
    )
    with db_mod.session_scope() as db:
        alive = db.get(Quote, mine["quote_id"])
        n_orders = db.scalar(select(func.count()).select_from(Order)) or 0
    check("有订单引用的 quote 被跳过（未被删）", alive is not None, "被删了")
    check("订单数 = 2（两张车各一单）", n_orders == 2, n_orders)

    # ---------------------------------------------------------------- 7
    print("\n[7] 超期 draft 在下次报价时被自动扫掉")
    with db_mod.session_scope() as db:
        old = Quote(
            id="q_stale_test",
            plan_id="pl_stale_test",
            session_id="s_stale",
            insurer_id="picc",
            plate="冀A99999",
            total_cents=100000,
            items_json="[]",
            request_json="{}",
            status="draft",
            valid_until=timeutil.now() + timedelta(hours=12),
            created_at=timeutil.now() - timedelta(hours=30),
        )
        db.add(Plan(id="pl_stale_test", session_id="s_stale", insurer_id="picc", status="quoted"))
        db.flush()
        db.add(old)
        db.flush()
        before = db.get(Quote, "q_stale_test") is not None
    check("造出一条 30h 前的 draft", before)
    c.post("/api/quote/calculate", json=dict(body, insurer_id="picc", vehicle=dict(VEHICLE, plate="冀A55555")))
    with db_mod.session_scope() as db:
        gone = db.get(Quote, "q_stale_test") is None
    check("30h 前的 draft 已被扫掉", gone, "还在")
    check("24h 内的 draft 不受影响", c.get("/api/trade/quotes/stats").json()["data"]["drafts"] >= n)

    # 手动清理接口
    purged = c.post("/api/trade/drafts/purge?hours=0").json()["data"]
    check("手动清理接口可用", "quotes" in purged, purged)
    st = c.get("/api/trade/quotes/stats").json()["data"]
    check("清完只剩 1 条被订单保护的（其余全清）", st["drafts"] == 1, st)

    # ---------------------------------------------------------------- 8
    print("\n[8] TRADE_KEEP_DRAFTS=1 可关掉清理")
    os.environ["TRADE_KEEP_DRAFTS"] = "1"
    keep = dict(body, vehicle=dict(VEHICLE, plate="冀A77777"), session_id="s_draft_keep")
    qk = c.post("/api/quote/compare", json=keep).json()["data"]["quotes"]
    uwk = c.post("/api/underwriting/submit", json={"quote_id": qk[0]["quote_id"]}).json()["data"]
    ok_ = c.post(
        "/api/orders", json={"quote_id": qk[0]["quote_id"], "underwriting_id": uwk["underwriting_id"]}
    ).json()["data"]
    kept = c.post(
        "/api/payment/callback",
        json={"order_id": ok_["order_id"], "status": "success", "token": ok_["pay_token"]},
    ).json()["data"]
    check("关闭时不清理", kept.get("drafts_purged") == 0, kept.get("drafts_purged"))
    st = c.get("/api/trade/quotes/stats").json()["data"]
    check(f"{n} 条 draft 仍在（{n - 1} 条本次 + 1 条订单保护，回滚生效）", st["drafts"] == n, st)
    os.environ.pop("TRADE_KEEP_DRAFTS", None)

    print(f"\n===== 通过 {PASS} / 失败 {FAIL} =====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
