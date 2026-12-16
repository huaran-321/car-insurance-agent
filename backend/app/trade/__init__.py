"""车险出单智能体 · 交易核心（B）。

C / A 只需要记住四个入口，按场景挑一个：

    # ① 一行接入（推荐，C 的 app/main.py 里就这一句）
    from app.trade import install
    install(app, seed=True)                 # 建表 + 信封 + 异常处理 + 挂路由 + 可选种子

    # ② 进程内直接调（C 的 LLM tool 层 / 状态机里）
    from app.trade import trade_api
    quote = trade_api.quote({...})

    # ③ LLM Function Calling（schema + 分发器都现成的）
    from app.trade import TOOL_SCHEMAS, run_tool
    result = run_tool("compare_plans", arguments, session_id=sid)   # {"ok":True,"data":...}

    # ④ 两个进程跑（B 单独起服务时）
    from app.trade import TradeClient       # 懒加载，没装 httpx 不影响前三种

目录：
    install.py       C 接入的唯一入口（幂等，一次搞定五件事）
    service_api.py   进程内门面（无网络、事务连贯）
    tools.py         LLM 工具层（8 个工具 + 永不抛异常的 run_tool）
    client.py        HTTP 客户端（两进程模式，解信封 + BizError 映射）
    router.py        REST 薄壳（22 个业务接口，前缀 /api）
    standalone.py    不依赖 C 也能单独起服务（并行开发、curl 自测）
    models.py        交易域 11 张表（契约 6.2）
    schemas.py       请求/响应模型（契约 5.3 字段名）
    pricing/         纯函数定价引擎（不碰数据库，可单测）
    services/        报价/核保/订单/保单/历史/批量 六个业务服务
"""

from __future__ import annotations

from typing import Any

from .install import health, install, sample_main_app, uninstall
from .router import trade_router
from .service_api import TradeAPI, trade_api
from .tools import TOOL_NAMES, TOOL_SCHEMAS, describe_tools, run_tool

__all__ = [
    # 接入
    "install",
    "uninstall",
    "health",
    "sample_main_app",
    # 进程内
    "trade_api",
    "TradeAPI",
    # LLM 工具层
    "TOOL_SCHEMAS",
    "TOOL_NAMES",
    "run_tool",
    "describe_tools",
    # REST
    "trade_router",
    # 两进程（懒加载）
    "TradeClient",
    "get_client",
]


def __getattr__(name: str) -> Any:
    """TradeClient / get_client 懒加载：没装 httpx 时前三种接入方式照常可用。"""
    if name in {"TradeClient", "get_client"}:
        from . import client as _client

        return getattr(_client, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
