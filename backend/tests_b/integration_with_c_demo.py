"""B 与 C 拼接演示（可运行）：模拟 C 的主应用把 B 挂进来，并走一遍进程内调用。

跑法：
    cd backend
    python tests/integration_with_c_demo.py

它证明四件事（也是"完美拼接"的验收点）：
1. 同一个 Base.metadata：C 的会话域表 + B 的交易域表共用一个 SQLite 文件，互不覆盖；
2. 同一个信封：C 全局启用 EnvelopeRoute 时，B 的路由不会出现 {code:{code:...}} 双层包裹；
3. 同一个异常体系：B 抛 BizError，C 的全局 handler 直接回标准错误信封；
4. 进程内门面：C 不需要对自己的端口发 HTTP，直接 trade_api.quote(...) 串起交易闭环，
   并且审计事件会同步广播到 C 的 /ws/admin 订阅队列。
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

_TMP = ROOT / "data" / "tests_tmp" / "trade_join"
_TMP.mkdir(parents=True, exist_ok=True)
for _f in ("app.db", "app.db-wal", "app.db-shm"):
    (_TMP / _f).unlink(missing_ok=True)
os.environ["DB_PATH"] = str(_TMP / "app.db")
os.environ.setdefault("PUBLIC_BASE_URL", "http://192.168.1.50:8000")

from fastapi import APIRouter, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import String  # noqa: E402
from sqlalchemy.orm import Mapped, mapped_column  # noqa: E402

from app.shared import audit, db as db_mod, timeutil  # noqa: E402
from app.shared.db import Base, create_all  # noqa: E402
from app.shared.envelope import BizError, EnvelopeRoute, install_exception_handlers, use_envelope_route, ok  # noqa: E402
from app.shared.error_codes import NOT_FOUND  # noqa: E402
from app.trade.models import TRADE_TABLES  # noqa: E402
from app.trade.router import trade_router  # noqa: E402
from app.trade.seed import seed_all  # noqa: E402
from app.trade.service_api import trade_api  # noqa: E402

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


# --------------------------------------------------------------------------- #
# 1. C 的会话域表（样例，真实项目在 app/core/models.py）
# --------------------------------------------------------------------------- #
class SessionRow(Base):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(128), default="")
    stage: Mapped[int] = mapped_column(default=1)
    created_at: Mapped[str] = mapped_column(String(32), default=timeutil.now_iso)


# --------------------------------------------------------------------------- #
# 2. C 的主应用（真实项目叫 app/main.py）
# --------------------------------------------------------------------------- #
def build_app() -> FastAPI:
    app = FastAPI(title="车险出单智能体（C 主应用 + B 模块）")

    # 关键顺序：先切默认 route_class，再 include_router
    use_envelope_route(app)
    install_exception_handlers(app)

    # C 自己的路由：登录、建会话
    core = APIRouter(prefix="/api", tags=["core"], route_class=EnvelopeRoute)

    @core.post("/auth/login")
    def login(payload: dict):
        if not payload.get("username"):
            raise BizError(40001, "用户名必填")
        return {"token": "jwt-demo-token", "user": {"username": payload["username"], "role": "user"}}

    @core.get("/sessions/{session_id}/state")
    def session_state(session_id: str):
        with db_mod.session_scope() as db:
            row = db.get(SessionRow, session_id)
            if row is None:
                raise BizError(NOT_FOUND, f"会话不存在：{session_id}")
            return {"session_id": row.id, "stage": row.stage, "title": row.title}

    @core.post("/sessions")
    def create_session(payload: dict):
        with db_mod.session_scope() as db:
            row = SessionRow(
                id=f"s_{len(payload)}_{timeutil.now().strftime('%H%M%S')}",
                user_id=payload.get("user_id", "u_01"),
                title=payload.get("title", "冀A88888"),
                stage=1,
            )
            db.add(row)
            db.flush()
            return {"session_id": row.id, "ws_url": f"/ws/chat/{row.id}"}

    app.include_router(core)
    app.include_router(trade_router)  # ← 只有这一行，B 就接上了

    # C 的 /ws/admin 用 audit_hub 订阅，这里只演示拿队列，不真起 WS
    @app.get("/api/_admin/audit_queue_size", tags=["core"])
    def audit_queue_size():
        q = trade_api.subscribe_audit()
        try:
            return {"subscribers": audit.audit_hub.subscriber_count, "pending": q.qsize()}
        finally:
            trade_api.unsubscribe_audit(q)

    # A 的模拟支付页（真实项目在 Vue 里，路由 /pay/:orderId）
    @app.get("/pay/{order_id}", include_in_schema=False)
    def pay_page(order_id: str):
        from fastapi.responses import HTMLResponse

        return HTMLResponse(f"<html><body><h3>模拟支付页</h3><p>订单 {order_id}</p></body></html>")

    return app


def main() -> int:
    # --- 建表：C 先建自己的，B 再建交易域，互不影响 ---
    create_all()                       # C 的 create_all()：全部已注册表（含 B 的）
    create_all(*TRADE_TABLES)          # B 单独再建一次：checkfirst，安全
    audit.ensure_table()
    counts = seed_all()
    print(f"seed: {counts}")

    app = build_app()
    c = TestClient(app)

    print("\n1) 表共存（同一个 SQLite 文件）")
    from sqlalchemy import text

    with db_mod.get_engine().connect() as conn:
        tables = {r[0] for r in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))}
    need_b = {"insurers", "quotes", "underwritings", "orders", "policies", "audit_events"}
    check("B 交易域表齐全", need_b <= tables, need_b - tables)
    check("C 会话域表同在", "sessions" in tables, sorted(tables)[:6])

    print("\n2) 信封不双包（C 全局 EnvelopeRoute + B 也声明了 EnvelopeRoute）")
    r = c.post("/api/auth/login", json={"username": "user01"})
    body = r.json()
    check("C 接口单层信封", body.get("code") == 0 and isinstance(body.get("data"), dict) and "code" not in body["data"], body)
    r = c.get("/api/insurers")
    body = r.json()
    check("B 接口单层信封", body.get("code") == 0 and "items" in body["data"], str(body)[:200])

    print("\n3) 统一异常体系")
    r = c.get("/api/sessions/not-exist/state")
    check("C 的 BizError -> 40401/404", r.json()["code"] == 40401 and r.status_code == 404, r.json())
    r = c.get("/api/quotes/q_not_exist")
    check("B 的 BizError -> 40401/404", r.json()["code"] == 40401 and r.status_code == 404, r.json())
    r = c.post("/api/quote/calculate", json={"vehicle": {}, "plan_items": [], "insurer_id": "picc", "start_date": "x"})
    check("参数校验 -> 40001/400", r.json()["code"] == 40001 and r.status_code == 400, r.json())

    print("\n4) 进程内门面（C 的真实用法：不绕 HTTP，一条链到底）")
    q = trade_api.subscribe_audit()
    try:
        session = c.post("/api/sessions", json={"user_id": "u_01", "title": "冀A88888"}).json()["data"]
        sid = session["session_id"]

        hist = trade_api.history(plate="冀A88888")
        check("query_last_year_plan 工具可用", hist["found"] and hist["last_year"]["ncd"] == "0.70", hist.get("lapse"))

        quote = trade_api.quote(
            {
                "vehicle": {
                    "plate": "冀A88888",
                    "model": "大众朗逸",
                    "register_date": "2021-06-15",
                    "seat_count": 5,
                    "purchase_date": "2021-06-15",
                    "purchase_price": 120000,
                },
                "holder": {"name": "张伟", "id_number": "130102199001011234", "phone": "13812345678"},
                "plan_items": [
                    {"code": "jqx"},
                    {"code": "szx", "amount": 2000000},
                    {"code": "csx", "amount": 120000},
                ],
                "insurer_id": "picc",
                "start_date": START_DATE,
                "session_id": sid,
            },
            request_id="req_c_001",
        )
        check("进程内报价返回裸 data", "quote_id" in quote and "items" in quote, list(quote)[:8])
        check("审计已广播到 C 的队列", q.qsize() >= 1, q.qsize())

        uw = trade_api.submit_underwriting({"quote_id": quote["quote_id"], "session_id": sid})
        check("核保通过", uw["status"] == "pass", uw)
        order = trade_api.create_order({"quote_id": quote["quote_id"], "underwriting_id": uw["underwriting_id"], "session_id": sid, "user_id": "u_01"})
        check("建单", order["status"] == "pending", order)
        paid = trade_api.payment_callback({"order_id": order["order_id"], "status": "success", "token": order["pay_token"]})
        check("支付 -> 出单", paid["status"] == "paid" and paid["policy_no"], paid)

        tl = trade_api.timeline(sid, limit=200)
        types = [e["event_type"] for e in tl["items"]]
        check("审计按 session 可回溯", "policy_issued" in types, types)
    finally:
        trade_api.unsubscribe_audit(q)

    print("\n5) A 直连 B 的接口（支付页 / 保单页）")
    r = c.get(f"/pay/{order['order_id']}")
    check("A 的 /pay/{orderId} 可访问", r.status_code == 200 and order["order_id"] in r.text)
    r = c.get(f"/api/policies/{order['order_id']}")
    check("保单 JSON 给 A 渲染", r.json()["data"]["policy_no"] == paid["policy_no"])
    r = c.post("/api/orders", json={"quote_id": quote["quote_id"], "underwriting_id": uw["underwriting_id"]})
    check("跨请求也幂等", r.json()["data"]["order_id"] == order["order_id"], r.json()["data"])

    print("\n6) 会话域/交易域一链到底（session -> plan -> quote -> uw -> order -> policy）")
    from sqlalchemy import select

    from app.trade.models import Order, Plan, Policy, Quote, Underwriting

    with db_mod.session_scope() as db:
        plan = db.scalars(select(Plan).where(Plan.session_id == sid)).first()
        qrow = db.get(Quote, quote["quote_id"])
        urow = db.get(Underwriting, uw["underwriting_id"])
        orow = db.get(Order, order["order_id"])
        prow = db.scalars(select(Policy).where(Policy.order_id == order["order_id"])).first()
        check("plan 挂在会话上", plan is not None and plan.session_id == sid)
        check("quote.plan_id 可回溯", qrow.plan_id == plan.id)
        check("uw -> quote", urow.quote_id == qrow.id)
        check("order -> quote", orow.quote_id == qrow.id)
        check("policy -> order", prow.order_id == orow.id)

    print(f"\n===== 通过 {PASS} / 失败 {FAIL} =====")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
