"""交易域业务服务层。

约定：所有函数签名为 `fn(db: Session, ...) -> dict`，**不在内部 commit**。
- HTTP 层：`get_db` 依赖统一提交；
- C 的进程内调用：`session_scope()` 包一层提交；
- 脚本/测试：显式 commit 或 rollback。
这样 C 想"报价+核保+建单"放进一个大事务里也不会半截脏数据。
"""

from . import base, batch, history, lifecycle, order, policy, quote, underwriting  # noqa: F401
