# AIOps Artisan · 智能运维平台

[![CI](https://github.com/aiops-art/aiops-artisan/actions/workflows/ci.yml/badge.svg)](https://github.com/aiops-art/aiops-artisan/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/aiops-art/aiops-artisan)](https://github.com/aiops-art/aiops-artisan/releases)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](https://www.python.org/)

**开源 AIOps 参考实现：告警聚合 → 根因判断 → 故障自愈（审批 + 外部执行） → 复盘沉淀，全部可审计、可自部署（Apache-2.0）。**

在线体验（只读 viewer 角色，无需注册）：<https://ai.aiops.art>

```bash
git clone https://github.com/aiops-art/aiops-artisan.git && cd aiops-artisan
python3 -m venv .venv && source .venv/bin/activate && pip install -r backend/requirements.txt
cd backend && uvicorn app.main:app --host 127.0.0.1 --port 8081   # 打开 http://127.0.0.1:8081
```

一个把「资产纳管 → 告警聚合 → 根因判断 → 故障自愈（审批 + 外部执行） → 复盘沉淀」串成闭环的 AIOps 开源参考实现。

单进程 Python 后端（SQLite / PostgreSQL + Alembic 迁移）+ 原生 JS 单页前端，一条命令启动。规则优先、模型可选；平台不保存生产凭据、不直连生产执行，所有动作走「白名单 + 预检 + 审批 + 外部执行通道 + 审计」。

> 状态：`v0.2.0` 可演示原型，**目前还不是上线即用的生产运维平台**（演示数据为 mock）。适合用作内部演示、教学、架构参考与二次开发底座。

![事件中心](docs/assets/screenshots/incidents.png)

## 功能一览

| 模块 | 能做什么 |
| --- | --- |
| 事件中心 | 多监控源告警归一化、时间窗聚合、静默/抑制/相似聚类降噪、规则根因 + 置信度、证据链、表头排序、筛选、事件抽屉处置 |
| 资产中心 / 资产拓扑 | 资产纳管（mock 或对接采集）、指标巡检与资产告警、与服务/集群的关系拓扑 |
| 故障自愈（自愈中心） | 生成处置计划（白名单动作 + 风险/预检/回滚点）→ 审批 → 执行/回填 → 审计，支持风险分级与高危 IM 签名审批 |
| 运维指令 | 模板化运维命令（低危直执 / 中危 UI 审批 / 高危 IM 签名审批）、预检、变更冻结窗口、执行记录、外部执行器 + 验签回调 |
| 定时巡检 | 复用只读指令模板按周期巡检，超阈值自动生成事件 |
| 告警质量 | 噪声排行、静默/维护窗口、规则热编辑与版本回滚、规则命中、误报反馈回流（自动调整置信度）、调优建议 |
| 历史趋势 / 安全态势 | 事件量 / 告警量 / MTTR 按天走势；安全基线自检、证书巡检、评分历史 |
| SLA 与 SLO | SLO 目标、可用性 / MTTA / MTTR、SLA 达成率、错误预算、燃烧率 |
| AI 报告 | 资产巡检 / 故障复盘 / 噪声审计 / 周期运行报告（Markdown + PDF），LLM 不可用时模板降级 |
| 知识检索 | 统一搜索 Runbook / 历史事件 / AI 报告 / 运维指令记录，并管理 Runbook |
| 系统设置 | 引擎状态、SSO 与 LLM 接入配置、通知渠道、访问统计、操作审计（含操作人 / 角色 / IP / 请求 ID） |
| 访问统计 | 解析访问日志输出 PV / UV / API / 状态码 / Top 路径与 IP（可排除自测 IP） |

| 自监控与保留 | `/health/live`、`/health/ready`、`/metrics` 指标与告警；`maintenance/prune` 支持 dry-run 清理历史数据 |

更多细节见 [docs/FEATURES.md](docs/FEATURES.md)。

## 截图

| 运维指令 | SLA 与 SLO |
| --- | --- |
| ![运维指令](docs/assets/screenshots/ops.png) | ![SLA](docs/assets/screenshots/sla.png) |

| 登录页 | 移动端 |
| --- | --- |
| ![登录](docs/assets/screenshots/login.png) | ![移动端](docs/assets/screenshots/mobile.png) |

## 快速开始

### 本地运行（Python 3.11+）

```bash
git clone https://github.com/aiops-art/aiops-artisan.git
cd aiops-artisan
python3 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
cd backend
uvicorn app.main:app --host 127.0.0.1 --port 8081
```

打开 <http://127.0.0.1:8081>，点「开发模式登录（Demo）」。默认 DEMO 角色是只读 `viewer`；本地要体验写操作 / 审批：

```bash
DEMO_ROLE=operator DEMO_RISK_BYPASS=true uvicorn app.main:app --host 127.0.0.1 --port 8081
```

### 使用 PostgreSQL（生产 / 并发推荐）

```bash
sudo -u postgres psql -c "CREATE USER artisan WITH PASSWORD 'change-me';" \\
                      -c "CREATE DATABASE aiops_artisan OWNER artisan;"
export DATABASE_URL='postgresql+psycopg://artisan:change-me@127.0.0.1:5432/aiops_artisan'
cd backend && uvicorn app.main:app --host 127.0.0.1 --port 8081
# 启动时自动执行 alembic upgrade head；也可手工：alembic -c alembic.ini upgrade head
```

默认 `DATABASE_URL` 为本地 SQLite 文件，无需额外配置即可试跑；生产建议 PostgreSQL（`psycopg` + `alembic` 已在依赖内）。

### Docker

```bash
cp backend/.env.example backend/.env   # 可选：按需修改端口/模型/密码等配置
docker compose up -d --build          # 默认带 PostgreSQL 16 + 应用
# http://127.0.0.1:8081
```

Compose 默认使用 PostgreSQL（数据卷 `artisan-pgdata`，默认密码 `artisan`，仅本地演示用）；要改用 SQLite 把 app 的 `DATABASE_URL` 改成 `sqlite:////data/aiops_artisan.db` 并挂载数据卷即可。

配置项说明见 [backend/.env.example](backend/.env.example)。

## 架构

![四层分工](docs/assets/architecture.png)

四层分工：

- **入口与身份**：SSO 单点登录与 DEMO 登录；RBAC（viewer / operator / admin）；全局读门禁；Webhook 签名验签与时间窗防重放。
- **判断与编排**：规则引擎（`rca_rules.yaml`）给根因与置信度；可选 LLM 只做判断与文本补充；聚合 / 静默 / 抑制；变更窗口与执行前预检。
- **执行与通道**：自愈计划与运维指令先过白名单与风险分级；平台不直接执行写操作，只向外部执行器下发签名任务并验证回调。内置本机演练执行器（写临时标记，不会真的重启服务）。
- **记录与度量**：证据链、操作审计、复盘与报告、SLO/SLA、访问统计、知识检索。

详见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 角色与权限

| 角色 | 能做什么 |
| --- | --- |
| `viewer`（DEMO 默认） | 查看全部业务视图与访问统计；写操作 / 审批返回 403；匿名访问读接口返回 401 |
| `operator` | viewer + 发起/审批运维指令、生成并执行自愈计划、触发扫描与巡检、维护接入配置与通知渠道 |
| `admin` | operator + 操作审计、SSO 登录配置、LLM 接入配置、规则热编辑与回滚、通知渠道与清理维护 |

前端只隐藏入口，权限由后端 `require_role` 逐个接口校验。另可在 `.env` 设置 `ADMIN_PASSWORD`，登录页出现管理员密码登录框（适合无 SSO 的单机部署；留空禁用）。

## 安全边界

- 平台**不保存**生产密码、云厂商密钥、集群凭据；执行只走外部执行通道。
- 运维指令风险三档：`low` 直执 / `medium` UI 审批 / `high` IM 签名审批（一次性 token、防重放）。
- 回调接口签名 + 时间戳 + 已用签名表，审批中的状态不允许被回调直接置完成。
- 默认 `AUTH_ENABLED=true`、`DEMO_ROLE=viewer`、`DEMO_RISK_BYPASS=false`；未配置 `SESSION_SECRET` 等密钥时自动生成本地随机密钥（`backend/.runtime_secrets.json`，0600）。
- 操作审计带操作人 / 角色 / IP / 请求 ID，审计表追加写防止篡改（见 Alembic 迁移）。
- 入站 Webhook 支持 HMAC 签名（`WEBHOOK_SIGNING_SECRET` + 300s 时间窗）。
- 发现安全问题请走 [SECURITY.md](SECURITY.md)，不要公开提交 issue。

## 模型接入（可选）

任何兼容 `/chat/completions` 的 OpenAI 风格端点都可以：云端厂商、兼容网关、本机 Ollama / vLLM。可在后台「系统设置 → 接入配置 → LLM 模型接入」配置（DB 覆盖环境变量、保存即生效、Key 不回显、带测试连通），也可在 `.env` 设置：

```
LLM_ENABLED=true
LLM_BASE_URL=https://api.deepseek.com/v1
LLM_MODEL=deepseek-chat
LLM_API_KEY=sk-...
```

LLM 不可用时全链路自动降级为规则 + 模板，不阻塞事件流。

## 测试

```bash
bash scripts/run_tests.sh                 # 24 套后端测试 + 前端静态检查 + JS 语法
PG_TEST_URL='postgresql+psycopg://user:pass@127.0.0.1:5432/aiops_artisan_pgtest' \
  bash scripts/run_pg_tests.sh            # PostgreSQL 集成回归（Alembic 建表 + 核心 API，禁止指向生产库）
WITH_SMOKE=1 bash scripts/run_tests.sh    # 追加 Playwright 前端冒烟（需本机 Chrome）
```

## 参与贡献

欢迎提交 issue、适配器实现、规则模板与界面改进，见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [ROADMAP.md](ROADMAP.md)。

特别欢迎的贡献方向：外部执行器适配器（AWX / Jenkins / Terraform）、真实监控源接入、异步任务队列与多副本、资源级 API key、实时推送、英文文档。

## 部署

systemd / 反向代理 / 备份恢复见 [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)；Helm chart 位于 `deploy/helm/aiops-artisan/`。

## 许可

[Apache License 2.0](LICENSE)。

> 演示环境使用模拟数据，请勿在公开演示实例中录入真实生产凭据或客户数据。
