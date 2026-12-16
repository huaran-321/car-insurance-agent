# trade/ —— B 的领地（契约 3 节）

- 在此目录建 `router.py`，暴露 `router = APIRouter()`，main.py 会自动挂到 `/api` 前缀下（出现在 /docs 即视为契约兑现，契约 10 节）
- 交易域表（insurers/base_premiums/vehicles/plans/plan_items/quotes/underwritings/orders/payments/policies/history_policies）由 B 自己的 init 脚本在同一 app.db 创建
- **审计义务（契约 13.2）**：每个业务动作调用 `app.shared.audit.emit()`，无审计事件的接口视为未完成
- 金额约定（契约 9.2）：保额整数元、保费 2 位小数**字符串**；错误码走 `app.shared.errors.ApiError`
- 种子数据 seed_data.py：演示车牌 冀A88888(正常续保) / 冀A66666(出过险) / 冀A00001(脱保需验车)
