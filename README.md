# 车险出单智能体 · 会话与智能体编排

> 把一段口语化的投保需求，变成一条**可审计、可回退、可接管、可批量**的七阶段出单流水线。

**项目性质**：3 人团队课程设计（期末项目）。本仓库为完整团队工程归档；**我负责 C 侧**：会话与 WebSocket 网关、七阶段状态机、LLM 工具编排、知识库 ETL 与检索注入、百度 OCR 接入、转人工、批量出单、审计与监控，以及接口契约和交付文档。

**技术栈**：FastAPI · SQLite（WAL）· WebSocket · DeepSeek Function Calling · 百度 OCR · Vue 3 + Element Plus  
**边界**：报价、核保、支付、保单为课程 Mock 交易核心（B 侧），不接入真实保司；OCR 为真实百度接口。

## 核心亮点

- **状态机约束 LLM**：`collect_info → recommend → confirm_identity → quote → underwriting → payment → policy` 七阶段。`state_machine` 是唯一 stage 写入口并做 CAS 校验，只允许契约内的服务端回退（4→2 / 5→4 / 5→3 / 6→4）；每轮按阶段拼 system prompt，配合硬规则（不默认险种 / 保司 / 起保日，一次最多追问 3 项，起保日 ≤ 今天+90 天，底线问题转人工）。
- **11 个 Function Calling 工具**：`save_fields`、`ocr_recognize`、`query_history`、`make_plans`、`confirm_plan`、`create_quote`、`submit_underwriting`、`submit_materials`、`refresh_quote`、`confirm_payment`、`request_handoff`。参数白名单校验，11 个工具由同一编排循环驱动。
- **会话与 WebSocket 网关**：握手鉴权、`request_id` 5 分钟去重、`resume{last_message_id}` 断线补发、30 秒心跳、归档会话拒连 4404；`/ws/admin` 广播 17 类审计事件。
- **人工接管、批量与审计**：转人工挂起 → 客服队列接管 → 关闭后恢复 AI；业务员 Excel 批量出单（10 列 / 5 MB / 500 行上限）；每步动作落库 + 广播，时间线可回放。
- **统一契约与安全**：统一响应信封 `{code,msg,data}`、9 组错误码、金额用 2 位小数字符串、`X-Request-Id` 三端透传；弱密钥启动拒绝、登录限流、签名文件 URL、`nosniff`、脱敏。

## 我负责的代码

| 范围 | 位置 |
| --- | --- |
| 会话 / WS 网关 / 状态机与 LLM 编排 / OCR / 转人工 / 批量 / 监控 | `backend/app/core/` |
| 接口契约与交付文档 | `docs/` |

前端在 `frontend/`（队友 A）；Mock 交易核心在 `backend/app/trade/`（队友 B）；`backend/app/shared/`（14 文件 1,174 行）为三人共改。完整分工与接口约定见 [docs/分工与接口契约文档.md](docs/分工与接口契约文档.md)。

## 质量验证

| 验证项 | 结果 |
| --- | --- |
| 交易层自动化（B 侧提供） | 153 / 153 |
| 智能体主链回归 | 31 / 31 |
| 业务规则回归 | 24 / 24 |
| 工具测试 / 转人工 / 归档 | 17 / 17、14 / 14、14 / 14 |
| 端到端冒烟 | 6 步 / 90 个信封 / 13 类事件 PASS |
| 安全实测 | 9 / 9 |
| 四路只读代码审查 | 发现 P0 8、P1 42、P2 63；P0 全修，演示关键 P1 已修并回归 |

补充背景、代表性问题（如营运性质误判导致保费虚高 60%、`15.5万` 解析成 15 元）和仍未处理的边界见 [docs/项目成果展示文档.md](docs/项目成果展示文档.md)、[docs/项目审查报告.md](docs/项目审查报告.md)。

## 快速开始（后端）

```powershell
cd backend
pip install -r ../requirements.txt
Copy-Item ../.env.example .env   # 然后填 key；局域网联调改 PUBLIC_BASE_URL
python scripts/init_db.py        # 建表 + 演示账号 user01/agent01/op01（密码均 123456）
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1   # 必须单 worker
```

验证：浏览器打开 http://127.0.0.1:8000/docs（OpenAPI 即活契约）；`python scripts/smoke_test.py` 跑通登录 → 建会话 → WS mock 剧本全链路。

### 局域网联调

1. 后端机 `.env` 设 `PUBLIC_BASE_URL=http://<后端机IP>:8000`
2. 防火墙放行 8000 / 5173（`dev_up.ps1` 有提示命令）
3. 同伴机冒烟四步：`curl /api/healthz` → 登录 → WS 连通 → 发消息有回复

### 演示账号

| 账号 | 角色 | 用途 |
| --- | --- | --- |
| user01 / 123456 | user | 普通用户投保 |
| agent01 / 123456 | agent | 业务员批量出单 |
| op01 / 123456 | operator | 人工接管 + 运营监控后台 |

演示专用种子车牌：冀A88888 正常续保；冀A66666 出过险涨价；冀A00001 脱保需验车。

## 归档说明

本仓库为课程设计团队工程归档。A 侧前端（`frontend/`）与 B 侧交易核心（`backend/app/trade/`）为队友代码，一并归档以便运行演示。仓库不含 `.env`、数据库文件、运行日志与浏览器测试配置。课程项目，报价 / 核保 / 支付为 Mock，不是生产投保系统。

---

## 相关项目

- [知序 ZhiXu · 个人学习助理 Agent](https://github.com/huaran-321/zhixu) — 个人独立完成，LangGraph + RAG + FastAPI + Vue3
- [AI 数字教师 · Helper 核心服务](https://github.com/huaran-321/ai-digital-teacher-helper) — 3 人团队，本人负责 Helper 核心服务
- [社区智治 · 安卓端与本地智能体网关](https://github.com/huaran-321/community-ai-android) — 3 人团队，本人负责 Android 端与网关
