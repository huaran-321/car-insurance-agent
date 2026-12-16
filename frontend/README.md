# frontend/ —— A 的领地（契约 2 节）

Vue3 + Vite + Element Plus。要点：
- axios baseURL 读 `VITE_API_BASE`，WS 地址读 `VITE_WS_BASE`（契约 12.4/12.5，跨机联调不写死）
- 所有请求生成 X-Request-Id 并透传（契约 10 节）
- 后端未就绪/不想起后端时：MOCK_WS=1 的剧本回放已覆盖全部事件类型（connected/agent_message流式delta/field_required/ocr_result/stage_changed/plan_updated/quote_result/underwriting_result/payment_redirect/order_status/policy_issued/handoff_triggered/agent_paused/agent_resumed/error），可直接联调聊天界面 7 种富卡片
- 阶段进度条 key 用契约 9.7 冻结枚举：collect_info/recommend/confirm_identity/quote/underwriting/payment/policy
- dev server: `npm run dev -- --host`（局域网可见，:5173）
