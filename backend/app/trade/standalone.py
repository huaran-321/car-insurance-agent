"""B 独立启动（并行开发 / curl 自测 / 联调排障用）。

启动：
    cd backend
    python -m app.trade.standalone           # 等价于 uvicorn app.trade.standalone:app --reload
    # 或
    uvicorn app.trade.standalone:app --host 0.0.0.0 --port 8000

与 C 集成后的区别只有一个：C 的 main.py 里 include_router(trade_router)，
不再需要这个文件。两者共用同一份代码与数据库，切过去零改动。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse

from ..shared import audit
from ..shared.db import create_all, get_engine
from ..shared.envelope import install_exception_handlers
from .models import TRADE_TABLES
from .router import trade_router
from .seed import seed_all

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)


def create_app(seed: bool = True) -> FastAPI:
    app = FastAPI(
        title="车险出单智能体 · 交易核心（B）",
        description="报价 / 核保 / 订单 / 支付 / 保单。契约见 docs/分工与接口契约文档.md",
        version="0.3.0",
    )
    install_exception_handlers(app)

    origins = os.getenv("CORS_ORIGINS", "*").split(",")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in origins if o.strip()],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-PDF-Fallback", "Content-Disposition", "X-Request-Id"],
    )

    create_all(*TRADE_TABLES)
    audit.ensure_table()
    if seed:
        counts = seed_all()
        logging.getLogger("app.trade").info("seed 完成：%s", counts)

    app.include_router(trade_router)

    @app.get("/healthz", tags=["ops"])
    def healthz():
        from sqlalchemy import text

        db_ok = True
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001
            db_ok = False
        return {
            "status": "ok" if db_ok else "degraded",
            "version": "0.3.0",
            "module": "trade",
            "db": "ok" if db_ok else "error",
            "public_base_url": os.getenv("PUBLIC_BASE_URL", ""),
        }

    demo_page = Path(__file__).with_name("static") / "mock_demo.html"

    @app.get("/demo", response_class=HTMLResponse, include_in_schema=False)
    def demo():
        """模拟前端（单文件，无构建、无依赖）：报价→核保→下单→支付→保单，并记录每次请求。"""
        if not demo_page.exists():
            return HTMLResponse("<h1>demo 页面缺失</h1>", status_code=404)
        return HTMLResponse(demo_page.read_text(encoding="utf-8"))

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "app.trade.standalone:app",
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8000")),
        reload=bool(os.getenv("RELOAD")),
    )
