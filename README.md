# 车险出单智能体

期末作业：七阶段车险出单对话智能体。**分工与接口契约文档（唯一事实来源）：[docs/分工与接口契约文档.md](docs/分工与接口契约文档.md) v0.3**

## 技术栈
FastAPI + SQLite(WAL) + Vue3(Element Plus) + DeepSeek(deepseek-chat) + 百度OCR；报价/核保/支付为 Mock 交易核心。

## 目录与 Owner
| 目录 | Owner | 内容 |
|---|---|---|
| frontend/ | A | Vue3 + Element Plus（Vite dev server :5173） |
| backend/app/core/ | C | 会话/WS网关/状态机+LLM编排/OCR/转人工/批量/监控 |
| backend/app/trade/ | B | Mock 保司：报价引擎/核保/订单支付/保单/历史数据 |
| backend/app/shared/ | 三人共有 | 改动需三人同意（契约 8 节） |
| backend/scripts/ | - | init_db / etl_knowledge / dev_up / smoke_test |
| docs/ | C | 契约文档 |

## 快速开始（后端）
```powershell
cd backend
pip install -r ../requirements.txt
Copy-Item ../.env.example .env   # 然后填 key；局域网联调改 PUBLIC_BASE_URL
python scripts/init_db.py        # 建表 + 演示账号 user01/agent01/op01（密码均 123456）
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1   # 必须单 worker（契约 9.3）
```
验证：浏览器开 http://127.0.0.1:8000/docs（OpenAPI 即活契约）；`python scripts/smoke_test.py` 跑通登录→建会话→WS mock 剧本全链路。

## 局域网联调（契约 12 节）
1. 后端机 `.env` 设 `PUBLIC_BASE_URL=http://<后端机IP>:8000`
2. 防火墙放行 8000/5173（dev_up.ps1 有提示命令）
3. 同伴机冒烟四步：curl /api/healthz → 登录 → WS 连通 → 发消息有回复

## 演示账号
| 账号 | 角色 | 用途 |
|---|---|---|
| user01 / 123456 | user | 普通用户投保 |
| agent01 / 123456 | agent | 业务员批量出单 |
| op01 / 123456 | operator | 人工接管 + 运营监控后台 |

## 演示专用种子车牌（B 的 seed_data.py 埋好，契约 10 节）
冀A88888 正常续保 · 冀A66666 出过险涨价 · 冀A00001 脱保需验车

## 归档说明

本仓库为课程设计团队工程归档。**本人负责 C 侧**：`backend/app/core/`（会话 / WS 网关 / 状态机与 LLM 编排 / OCR / 转人工 / 批量 / 监控）以及 `docs/` 中的接口契约与交付文档；A 侧前端（`frontend/`）与 B 侧交易核心（`backend/app/trade/`）为队友代码，一并归档以便运行演示。仓库不含 `.env`、数据库文件、运行日志与浏览器测试配置。
