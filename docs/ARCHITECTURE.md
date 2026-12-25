# 架构说明

## 总体形状

```
┌──────────────────────────────────────────────────────────────────┐
│  前端单页（frontend/index.html + app.css + app.js，无构建链）       │
│  hash 路由：事件中心 / 资产 / 拓扑 / 自愈 / 指令 / 巡检 / 质量 / 趋势 │
│  / 安全 / SLO / 报告 / 知识检索 / 系统设置                          │
└───────────────────────────┬──────────────────────────────────────┘
                            │ /api/*（会话 Cookie 或 Bearer / X-API-Token）
┌───────────────────────────▼──────────────────────────────────────┐
│  FastAPI 单进程（backend/app/main.py）                             │
│  入口与身份 → 判断与编排 → 执行与通道 → 记录与度量                    │
└───────────┬───────────────────────────────┬──────────────────────┘
            │ SQLAlchemy（默认 SQLite）       │ 外部：LLM / 执行器 / 通知 / Webhook
     ┌──────▼──────┐                 ┌──────▼──────────────────────┐
     │ 单文件数据库 │                 │ 执行侧：AWX / Jenkins / 自建  │
     │ app.db      │                 │ 凭据只存在执行侧              │
     └─────────────┘                 └─────────────────────────────┘
```

## 后端目录

| 路径 | 职责 |
| --- | --- |
| `app/main.py` | 应用入口、中间件（读门禁、no-cache 前端）、路由挂载、启动初始化（资产 seed、巡检调度、Zabbix 轮询） |
| `app/core/config.py` | 全部环境变量配置（pydantic-settings） |
| `app/core/security.py` | 会话/服务令牌校验、`require_role`、审计写入、Webhook 验签 |
| `app/core/runtime_secrets.py` | 未配密钥时生成运行期随机密钥（0600） |
| `app/api/*.py` | 路由：`routes.py`（事件/设置/统计）、`asset_routes.py`、`remediation_routes.py`、`ops_routes.py`、`auth_routes.py`、`modules_routes.py`（值班/变更窗口/SLO/巡检/知识/IM/周期报告）、`insight_routes.py`、`webhook_routes.py`、`integration_routes.py`、`notify_routes.py` |
| `app/services/*.py` | 业务：`incident_engine`（聚合/收敛）、`rule_loader`、`evidence_collectors`、`llm_adapter` + `llm_config`、`ai_report_service`、`governance_service`、`change_service`、`asset_service`、`executor_service`、`ops_service`、`ansible_worker`、`session_service`、`settings_store`、`slo_service`、`inspection_service`、`knowledge_service`、`im_service`、`report_service`、`traffic_service` 等 |
| `app/rules/*.yaml` | RCA 规则、抑制规则、运维指令白名单模板 |
| `app/playbooks/` | 本机演练 playbook（只写临时标记） |
| `tests/test_*.py` | 20 套独立测试脚本（临时 SQLite + 环境变量隔离） |

## 数据流（一次事件）

1. `POST /api/webhook/alertmanager`（或 `/api/webhook/*` 多监控源适配）→ 验签 → `NormalizedAlert` → 指纹去重 + 时间窗聚合 → 静默/抑制判断 → `Incident` + `Alert`。
2. 规则引擎匹配 `rca_rules.yaml` → `root_cause` + `confidence`；证据采集器收集 Prometheus/Loki/K8s/资产指标（未配置时降级）。
3. 匹配 Runbook → 写入建议；可选 LLM 补充判断与报告（失败降级模板）。
4. 操作者（或自愈计划）发起处置：白名单模板 → 风险分级 → 预检（探活/资产指标/变更）→ 审批 → 外部执行器 → 验签回调 → 执行结果回填证据链 → 审计。
5. 解决事件 → 复盘沉淀 → 相似事件检索 / 知识检索 / 调优建议。

## 执行器契约（对接 AWX / Jenkins / Terraform 的入口）

- 模板在 `app/rules/ops_commands.yaml`，字段包含 `executor`、`risk`、`readonly`、参数定义。
- 平台发起 run 后：
  - `executor = simulator`：本地模拟结果；
  - `executor = local_ansible`：`ansible_worker` 只跑 `connection=local` 的演练 playbook；
  - 外部：平台向 `OPS_EXECUTOR_URL` 下发签名任务，或调用外部系统 API；执行侧完成后回调 `POST /api/ops/runs/{id}/callback`（需 `X-Timestamp` + `X-Signature`，HMAC 覆盖 `{ts}.{body}`，时间窗 300s，已用签名存 `used_callback_sigs` 防重放）。
- 回调只能推进允许的状态，不能把 `pending_approval` 置为完成；审批 token 与回调签名分离。
- 平台侧记录：`ops_runs`（状态机、external_id、参数、输出脱敏摘要、审计）。

## 权限矩阵

| 能力 | viewer | operator | admin |
| --- | --- | --- | --- |
| 查看事件 / 资产 / 拓扑 / 质量 / 趋势 / 安全 / SLO / 报告 / 知识检索 / 访问统计 | ✅ | ✅ | ✅ |
| 发起 / 审批 / 拒绝运维指令、自愈计划 | ❌ 403 | ✅ | ✅ |
| 资产扫描、巡检计划维护、变更窗口维护 | ❌ 403 | ✅ | ✅ |
| 查看引擎状态、`/api/settings` | ❌ 403 | ✅ | ✅ |
| 维护通知渠道、接入配置 | ❌ 403 | 视接口 | ✅ |
| 操作审计 `/api/audit`、SSO 配置、LLM 配置 | ❌ 403 | ❌ 403 | ✅ |
| 匿名访问任意 `/api`（除 `/api/auth/*`、`/api/health`） | 401 | 401 | 401 |

角色来源：DEMO 登录取 `DEMO_ROLE`（默认 `viewer`）；SSO 用户按 `RBAC_ADMINS` / `RBAC_OPERATORS` 匹配（sub/name/email，大小写不敏感），未命中取 `RBAC_DEFAULT_ROLE`（默认 `viewer`）；服务令牌 `API_TOKEN` 视为 admin。

## 配置优先级

- SSO 与 LLM 配置：数据库 `app_settings` > 环境变量；后台保存即生效（无需重启），密钥不回显、留空不修改。
- 其余配置：`.env` / 环境变量。

## 时间口径

- 后端数据库统一存 UTC-naive；前端按本地时区展示（hover 显示 UTC）；`datetime-local` 表单值通过 `localInputToUtc()` 转换。

## 已知限制

- 单进程 + SQLite，同步执行；无队列/多副本/压测数据。
- 演示数据为 mock；未接真实监控源、真实执行器、真实 SSO 与通知渠道。
- 权限仅到角色级；API key 为单一服务令牌。
- 访问统计只读取当前 access log（不含轮转旧文件）。
