"""FastAPI 入口（契约 10 节）：CORS / X-Request-Id 透传 / 统一错误处理 / healthz。
启动：uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1   （必须单 worker，契约 9.3）"""
import contextvars
import logging
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.shared import audit as audit_mod
from app.shared import db as dbmod
from app.shared.config import check_secrets, settings
from app.shared.errors import ApiError, api_error_handler, unhandled_error_handler
from app.trade.install import install as trade_install
from app.core import (router_admin, router_auth, router_batch, router_files,
                      router_handoff, router_sessions, trade_client, ws_admin,
                      ws_gateway)
from app.core.ws_gateway import hub

request_id_var: contextvars.ContextVar = contextvars.ContextVar("request_id", default="-")


class _RidFilter(logging.Filter):
    def filter(self, record):
        record.request_id = request_id_var.get()
        return True


def _setup_logging():
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"))
    handler.addFilter(_RidFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    root.addFilter(_RidFilter())


@asynccontextmanager
async def lifespan(app: FastAPI):
    _setup_logging()
    check_secrets()   # 弱密钥直接拒绝启动（P0）
    dbmod.init_db()
    audit_mod.ensure_table()   # audit_events 归 ORM 建（B/C 共用一张表）
    settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    hub.loop = __import__("asyncio").get_running_loop()
    logging.getLogger("app").info(
        "backend up: PUBLIC_BASE_URL=%s MOCK_WS=%s MOCK_LLM=%s MOCK_OCR=%s",
        settings.PUBLIC_BASE_URL, settings.MOCK_WS, settings.MOCK_LLM, settings.MOCK_OCR)
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="车险出单智能体", version="0.3.0", lifespan=lifespan,
                  docs_url="/docs", openapi_url="/openapi.json")

    if "*" in settings.CORS_ORIGINS:
        app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False,
                           allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Request-Id"])
    else:
        app.add_middleware(CORSMiddleware, allow_origins=settings.CORS_ORIGINS,
                           allow_credentials=True, allow_methods=["*"], allow_headers=["*"],
                           expose_headers=["X-Request-Id"])

    @app.middleware("http")
    async def request_id_mw(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        request_id_var.set(rid)
        response = await call_next(request)
        response.headers["X-Request-Id"] = rid
        return response

    # B 交易核心：建表/信封/异常/路由/种子 一次装好（必须在自己 include_router 之前）
    trade_report = trade_install(app, seed=True)
    logging.getLogger("app").info("trade installed: %s", trade_report)

    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(Exception, unhandled_error_handler)

    app.include_router(router_auth.router, prefix="/api")
    app.include_router(router_sessions.router, prefix="/api")
    app.include_router(router_files.router, prefix="/api")
    app.include_router(ws_gateway.router)          # /ws/chat/{sid}（无 /api 前缀）
    app.include_router(router_admin.router, prefix="/api")   # 13.3 监控后台 REST
    app.include_router(ws_admin.router)            # /ws/admin（无 /api 前缀）
    app.include_router(trade_client.router, prefix="/api")   # mock_pay 模拟第三方支付页
    app.include_router(router_handoff.router, prefix="/api")  # 23~26 号：转人工平台
    app.include_router(router_batch.router, prefix="/api")    # 27~29/35 号：批量出单

    @app.get("/api/healthz", tags=["ops"])
    async def healthz(deep: int = 0):
        out = {"status": "ok", "time": dbmod.now_iso(), "db": "ok",
               "mock": {"ws": settings.MOCK_WS, "llm": settings.MOCK_LLM, "ocr": settings.MOCK_OCR},
               "config": {"deepseek_key": bool(settings.DEEPSEEK_API_KEY),
                          "baidu_ocr_key": bool(settings.BAIDU_API_KEY and settings.BAIDU_SECRET_KEY)}}
        try:
            conn = dbmod.connect()
            conn.execute("SELECT 1").fetchone()
            conn.close()
        except Exception as e:
            out["db"] = f"fail: {e}"
            out["status"] = "down"
        if deep and out["db"] == "ok":
            out["deep"] = {}
            if settings.DEEPSEEK_API_KEY:
                try:
                    async with httpx.AsyncClient(timeout=15) as client:
                        r = await client.post(
                            settings.DEEPSEEK_BASE_URL.rstrip("/") + "/chat/completions",
                            headers={"Authorization": "Bearer " + settings.DEEPSEEK_API_KEY},
                            json={"model": settings.DEEPSEEK_MODEL, "max_tokens": 1,
                                  "messages": [{"role": "user", "content": "ping"}]})
                    out["deep"]["deepseek"] = "ok" if r.status_code == 200 else f"http {r.status_code}"
                except Exception as e:
                    out["deep"]["deepseek"] = f"fail: {type(e).__name__}"
            else:
                out["deep"]["deepseek"] = "not configured"
            if settings.BAIDU_API_KEY and settings.BAIDU_SECRET_KEY:
                try:
                    async with httpx.AsyncClient(timeout=10) as client:
                        r = await client.get(
                            "https://aip.baidubce.com/oauth/2.0/token",
                            params={"grant_type": "client_credentials",
                                    "client_id": settings.BAIDU_API_KEY,
                                    "client_secret": settings.BAIDU_SECRET_KEY})
                    out["deep"]["baidu_ocr"] = "ok" if r.status_code == 200 and "access_token" in r.text else f"http {r.status_code}"
                except Exception as e:
                    out["deep"]["baidu_ocr"] = f"fail: {type(e).__name__}"
            else:
                out["deep"]["baidu_ocr"] = "not configured"
            if any(str(v).startswith("fail") for v in out["deep"].values()):
                out["status"] = "degraded"
        return JSONResponse(status_code=200 if out["status"] != "down" else 503, content=out)

    # 答辩/内网：前端 dist 由本服务同源托管（8000 单端口入口），
    # 规避跨源 CORS 与局域网源页面 XHR 被客户端拦截的问题；4173 静态服务仍保留作开发预览。
    from fastapi.responses import FileResponse
    from pathlib import Path as _Path
    _DIST = _Path(__file__).resolve().parents[2] / "frontend" / "frontend" / "dist"

    @app.get("/", tags=["ops"], include_in_schema=False)
    async def spa_root():
        return FileResponse(_DIST / "index.html")

    @app.get("/{full_path:path}", tags=["ops"], include_in_schema=False)
    async def spa(full_path: str):
        if full_path.startswith(("api/", "ws/")):
            # 拼错的接口必须 404，而不是回 200 + index.html —— 否则联调时字符串/数组全部错位
            raise ApiError(40401, f"接口不存在：/{full_path}")
        if full_path:
            candidate = (_DIST / full_path).resolve()
            if candidate.is_file() and candidate.is_relative_to(_DIST.resolve()):
                return FileResponse(candidate)
        return FileResponse(_DIST / "index.html")

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, workers=1)
