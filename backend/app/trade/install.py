"""C 主应用接入 B 的唯一入口：`install(app)` 一行搞定。

为什么要有这个文件？
    B 的接入原来散在四处（建表、信封、异常处理、挂路由），C 要按顺序抄四段代码，
    顺序错了就出现"信封没包上""表不存在""异常变 500 纯文本"这些坑。
    这里把它们收成一个幂等函数：调用两次也不会重复挂路由、重复建表。

C 的 app/main.py 只需要：

    from fastapi import FastAPI
    from app.trade import install

    app = FastAPI()
    install(app, seed=True)          # 开发期灌种子；生产不传 seed

    # 顺序要求：install() 要在 C 自己的 include_router 之前调，
    # 因为它会把 app 的默认 route_class 切成 EnvelopeRoute（全局生效）。

做了什么（按执行顺序）：
    1. ensure_tables : Base.metadata.create_all(*TRADE_TABLES)  幂等，不会重复建
    2. envelope      : 若 app 还是默认 APIRoute，切 EnvelopeRoute（C 已切则跳过）
    3. handlers      : 注册 BizError/校验错误/兜底异常 → 统一信封
    4. router        : include_router(trade_router)，前缀 /api 已在 router 内
    5. seed          : 可选灌种子（46 保司 / 36 车型 / 20 条历史保单）

不做什么：
    - 不改 C 的目录、不碰 C 的表、不注册 C 的中间件；
    - 不 commit 任何业务数据（install 只建结构）。
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.routing import APIRoute

from ..shared import db as db_mod
from ..shared.envelope import EnvelopeRoute, install_exception_handlers, use_envelope_route
from .models import TRADE_TABLES
from .router import trade_router

logger = logging.getLogger("app.trade")

_STATE_KEY = "trade_installed"


def install(
    app: FastAPI,
    *,
    with_router: bool = True,
    ensure_tables: bool = True,
    envelope: bool = True,
    exception_handlers: bool = True,
    seed: bool = False,
) -> dict[str, Any]:
    """把交易域装进 C 的 FastAPI 应用。幂等：重复调用只返回首次的报告。

    参数：
        with_router       是否挂 REST 路由（若 C 只用进程内门面，可以传 False）
        ensure_tables     是否建交易域表（C 自己已经 create_all() 过可以传 False）
        envelope          是否把 app 默认 route_class 换成 EnvelopeRoute
        exception_handlers 是否注册全局异常处理
        seed              是否灌种子数据（开发/演示用）

    返回接入报告，可以直接打进启动日志或 /health：
        {"installed": True, "router": 22, "tables": 11, "envelope": "switched",
         "exception_handlers": True, "seed": {"insurers": 46, ...}}
    """
    already = getattr(app.state, _STATE_KEY, None)
    if already:
        return {**already, "installed": True, "reused": True}

    report: dict[str, Any] = {"installed": True, "reused": False}

    # 1. 建表（checkfirst=True，已有表不动、不丢数据）
    if ensure_tables:
        db_mod.create_all(*TRADE_TABLES)
        report["tables"] = len(TRADE_TABLES)
    else:
        report["tables"] = 0

    # 2. 信封：只在 app 还是默认 APIRoute 时切换，C 已换过就尊重 C 的选择
    if envelope:
        current = getattr(app.router, "route_class", APIRoute)
        if current is APIRoute:
            use_envelope_route(app)
            report["envelope"] = "switched"
        elif issubclass(current, EnvelopeRoute):
            report["envelope"] = "already"
        else:
            report["envelope"] = f"kept:{current.__name__}"
    else:
        report["envelope"] = "skipped"

    # 3. 异常处理（BizError -> {code,msg,data}，参数错误 -> 40001）
    if exception_handlers:
        install_exception_handlers(app)
        report["exception_handlers"] = True
    else:
        report["exception_handlers"] = False

    # 4. 挂路由（前缀 /api 已在 trade_router 里，别再加）
    if with_router:
        before = len(app.routes)
        app.include_router(trade_router)
        report["router"] = len(app.routes) - before
    else:
        report["router"] = 0

    # 5. 种子（开发期；seed_all 内部判断已存在则跳过）
    if seed:
        from .seed import seed_all

        report["seed"] = seed_all(create=ensure_tables)
    else:
        report["seed"] = None

    setattr(app.state, _STATE_KEY, report)
    logger.info(
        "trade installed: router=%s tables=%s envelope=%s seed=%s",
        report["router"],
        report["tables"],
        report["envelope"],
        report["seed"],
    )
    return report


def uninstall(app: FastAPI) -> None:
    """仅测试用：摘掉交易域路由，便于同一个进程反复验证接入。"""
    app.router.routes = [
        r for r in app.router.routes if not getattr(r, "path", "").startswith("/api/")
    ]
    if hasattr(app.state, _STATE_KEY):
        delattr(app.state, _STATE_KEY)


def health() -> dict[str, Any]:
    """接入自检：不查业务数据，只回报结构是否就绪（给 C 的 /health 用）。"""
    from sqlalchemy import inspect

    engine = db_mod.get_engine()
    has = set(inspect(engine).get_table_names())
    missing = [t.name for t in TRADE_TABLES if t.name not in has]
    return {
        "engine": getattr(engine.url, "database", None) or str(engine.url),
        "tables": len([t for t in TRADE_TABLES if t.name in has]),
        "expected": len(TRADE_TABLES),
        "missing": missing,
        "ready": not missing,
    }


def sample_main_app(*, seed: bool = True) -> FastAPI:
    """给 C 直接照抄的最小主应用（也用于测试 install 的完整性）。"""
    app = FastAPI(title="car-insurance-agent (C + B)", version="0.3.0")
    install(app, seed=seed)

    @app.get("/healthz")
    def _healthz() -> Optional[dict]:  # noqa: ANN202
        return {"status": "ok", "trade": health()}

    return app
