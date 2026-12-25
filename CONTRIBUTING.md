# 贡献指南

感谢参与 AIOps Artisan！无论是 bug 反馈、文档修正、示例模板还是新模块实现，都欢迎。

## 开发环境

```bash
git clone https://github.com/aiops-art/aiops-artisan.git
cd aiops-artisan
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
# 可选：前端冒烟测试
pip install playwright && python3 -m playwright install chromium
```

启动本地服务：

```bash
cd backend
DEMO_ROLE=operator DEMO_RISK_BYPASS=true uvicorn app.main:app --host 127.0.0.1 --port 8081
```

## 提交前自检

```bash
bash scripts/run_tests.sh              # 必须全绿
node --check frontend/app.js           # 改前端时
WITH_SMOKE=1 bash scripts/run_tests.sh # 改界面时建议跑
```

约定：

- 后端测试不用 pytest，直接 `python3 tests/test_*.py`；新功能请配套测试（临时 SQLite + 环境变量隔离）。
- 改前端记得升 `frontend/index.html` 里的静态资源版本号。
- 不提交 `.env`、`*.db`、`backend/.runtime_secrets.json`、`backend/.ansible_runs/`、`backups/`。
- 不把真实生产数据、生产凭据、内网地址写进仓库、测试或截图。

## 提交 PR

1. 从 `main` 拉分支：`feat/xxx`、`fix/xxx`、`docs/xxx`。
2. 一个 PR 只做一件事，描述里写清背景、改动点、怎么验（附命令/截图）。
3. 提交信息建议：`feat(ops): 增加 AWX 适配器` / `fix(ui): 修复事件表格列宽`。
4. 保证 CI 通过（后端测试、前端静态检查、前端冒烟、Docker 构建）。
5. 涉及新配置项时同步更新 `backend/.env.example` 与 README。

## 接新执行器 / 监控源

- 执行器：实现 `ops_service` / `executor_service` 的外部执行契约（下发签名任务 → 回调 `/api/ops/runs/{id}/callback`），凭据只放执行侧。
- 监控源：归一化成 `NormalizedAlert` 走 `ingest_normalized_alerts`，参考 `backend/app/api/webhook_routes.py`。
- 新模块请补路由、权限（`require_role`）、审计、测试与 README 功能表。

## Code of Conduct

参与本项目即表示同意遵守 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。
