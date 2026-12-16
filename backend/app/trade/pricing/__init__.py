"""定价引擎（纯函数，不碰数据库，方便单元测试 + 被 C 直接复用）。

对外只有两个入口：
    pricing.engine.calculate(...)   -> PricingResult
    pricing.engine.explain(result)  -> 给 LLM/前端解释保费构成的中文句子

输入刻意设计成"扁平 dict"而不是 ORM 对象：C 调 B 时拿到的就是 JSON，
服务层也只是把 ORM 转成 dict 再传进来，这层可以脱离框架独立测试。
"""

from . import engine, rates  # noqa: F401
