# 功能与 API 明细

> 本文是模块级 API 与实现说明，内容较细，部分界面文案/入口可能随版本调整；快速上手请看仓库根目录 [README.md](../README.md)。


开源优先的智能运维平台：把 Prometheus Alertmanager 告警聚合成 Incident，用规则引擎 + 证据链 + Runbook 给出根因判断和处置建议。

内建**云资产管理**能力：资产纳管（14 个 mock 资产 / 5 分组 / 1 region，`ASSET_REGIONS` 可调）、CMS 指标巡检、资产图谱、资产告警——并桥接进 Incident 引擎（超阈值指标自动成 Incident、命中 RCA 规则、匹配 Runbook、走通知渠道、指标恢复自动收敛）。

## 快速启动

```bash
cd backend
python3 -m pip install -r requirements.txt
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8081
```

打开 http://127.0.0.1:8081，点「加载 Demo 数据」。

Docker:
```bash
docker compose up -d --build
# http://127.0.0.1:8081
```

## 功能

- 告警接入：Alertmanager Webhook `POST /api/webhook/alertmanager`，指纹去重 + 时间窗聚合
- 规则引擎：`backend/app/rules/rca_rules.yaml`，支持热加载 `POST /api/settings/rules/reload`
- Runbook 智能匹配：按服务/症状关键词自动注入 Incident 建议，可在页面增删改
- 证据链：Prometheus/Loki/K8s adapter（未配置时用 demo collector），时间线展示
- LLM Adapter：OpenAI 兼容 / Ollama，未启用或失败自动降级到规则
- 历史趋势：`GET /api/trends/ops?days=7`（按天事件/告警/严重级别/MTTR/静默抑制）、`GET /api/trends/metrics?asset_id=&metric=`（指标快照历史）、`POST /api/assets/seed-history?days=7`（生成 synthetic 演示历史）
- 安全态势：`GET /api/security/posture?days=7`（平台安全基线自检 + 安全类告警关键词识别 + TLS 证书巡检，配置 `SECURITY_TLS_TARGETS` 后联网检查）
- 故障自愈（M2）：`POST /api/remediation/plans` 生成计划（动作白名单 + 风险/预检/回滚，LLM 或模板）、`GET /api/remediation/plans`、`GET /api/remediation/plans/{id}`、`POST .../approve`、`POST .../reject`、`POST .../record-result`；`REMEDIATION_MODE=advice`（L0 建议，默认）/ `executable`（L1 审批后由外部通道执行）
- AI 报告：`POST /api/ai/reports`（`type=asset_health` 资产巡检 / `type=incident_fault` 故障复盘），LLM 不可用自动模板降级（`fallback=true`，零 token），结果落库 `ai_reports`；`GET /api/ai/reports` 历史、`GET/DELETE /api/ai/reports/{id}`
- 告警治理：静默 / 维护窗口（`POST/GET/DELETE /api/silences`，命中照常入库但不通知）、本地抑制规则（`rules/inhibit_rules.yaml`）、告警质量反馈（`POST /api/incidents/{id}/feedback` 有效/误报）、噪声分析（`GET /api/analytics/noise`）
- 变更关联：`POST /api/changes` 登记发布/配置变更，Incident 创建时自动匹配故障前 N 分钟（`CHANGE_CORRELATION_MINUTES`，默认 60）内同 service/cluster 的变更，写入证据链、提升置信度（+8）、触发「疑似变更引入」规则；`GET /api/incidents/{id}/changes` 查询
- 资产纳管：`POST /api/assets/scan/start` 扫描、`GET /api/assets/dashboard` 大盘、`GET /api/asset-graph` 拓扑、`GET /api/asset-alerts` 资产告警（首启自动纳管，可用 `ASSET_DEMO_SEED=false` 关闭）
- 运维 AI：`POST /api/ai/asset-report` 巡检报告（LLM 未启用时模板降级）、`POST /api/ai/self-heal` 自愈计划（只出计划不执行）
- 通知渠道：飞书 / 钉钉 / Slack / 通用 Webhook（支持加签），新 Incident 与恢复自动推送，`POST /api/settings/notify/test` 可测
- 告警恢复闭环：Alertmanager `resolved` 自动关闭告警并收敛 Incident；再次 firing 自动重开新 Incident
- 多集群与过滤：`GET /api/incidents?cluster=&severity=&status=&q=&limit=&offset=`，`GET /api/clusters`
- 复盘导出：`GET /api/incidents/{id}/report` 输出 Markdown 复盘（症状/时间线/根因/建议）
- 操作审计：`GET /api/audit`
- 可选鉴权：`AUTH_ENABLED=true` + `API_TOKEN`，请求头 `X-API-Token`
- 冒烟测试：`cd backend && python3 tests/test_smoke.py`（独立临时库，40 项断言）

## API 一览

| Method | Endpoint | 说明 |
|--------|----------|------|
| GET | `/api/health` | 健康检查 |
| GET | `/api/dashboard` | 总览指标（含按集群/服务/级别分布） |
| GET | `/api/clusters` | 集群列表与 open/total 计数 |
| GET | `/api/incidents` | 列表；支持 `status/cluster/namespace/severity/q/limit/offset`，`X-Total-Count` 返回总数 |
| GET | `/api/incidents/{id}` | 详情（关联告警 + 证据链） |
| GET | `/api/incidents/{id}/report` | 导出 Markdown 复盘 |
| POST | `/api/incidents/{id}/ack` | 确认 |
| POST | `/api/incidents/{id}/resolve` | 手动解决（触发恢复通知） |
| POST | `/api/incidents/{id}/collect` | 采集证据链 |
| POST | `/api/incidents/{id}/analyze` | LLM 分析（未启用自动降级） |
| POST | `/api/incidents/{id}/rescore` | 按规则重算根因 |
| POST | `/api/incidents/{id}/notify` | 手动推送通知 |
| POST | `/api/webhook/alertmanager` | Alertmanager Webhook（firing + resolved） |
| POST | `/api/changes` | 登记变更（发布/配置/扩缩容） |
| GET | `/api/changes` | 变更列表（service/cluster/env/minutes） |
| GET | `/api/incidents/{id}/changes` | 事件关联的近期变更 |
| POST/GET/DELETE | `/api/silences` | 静默 / 维护窗口（命中的告警照常入库但不通知） |
| POST | `/api/incidents/{id}/feedback` | 告警质量反馈（true_positive / false_positive + reason） |
| GET | `/api/incidents/{id}/feedback` | 查询该事件的反馈 |
| GET | `/api/analytics/noise` | 噪声分析（Top alertname/service、规则命中、误报率） |
| GET | `/api/trends/ops` | 运维趋势（按天事件/告警/MTTR） |
| GET | `/api/trends/metrics` | 资产指标历史序列 |
| POST | `/api/assets/seed-history` | 生成合成指标历史（demo，synthetic 标记） |
| GET | `/api/security/posture` | 安全态势（基线自检 + 安全告警 + TLS 巡检） |
| POST | `/api/webhooks/{source}` | 多监控源入站：alertmanager / zabbix / grafana / aliyun / generic（adapter 映射后走统一告警链路） |
| GET | `/api/webhooks/inbound` | 各监控源接收统计（今日/累计/错误/最近一次时间与结果） |
| POST | `/api/remediation/plans/{id}/precheck` | 手动执行计划预检（HTTP 探活/资产指标/变更复核） |
| GET | `/api/incidents/{id}/similar` | 相似历史事件（同服务/同根因） |
| GET | `/api/analytics/tuning-suggestions` | 误报反馈回流：静默草稿 / 阈值建议 |
| GET | `/api/auth/config` | 登录页配置（是否启用登录页 / SSO 是否配置 / 演示模式） |
| GET | `/api/auth/me` | 当前会话（cookie `aiops_session` 或 `Authorization: Bearer`） |
| POST | `/api/auth/demo-login` | DEMO 演示模式登录（无需账号，签发 HMAC 会话并写 cookie） |
| GET | `/api/auth/sso/start` | SSO（通用 OIDC 授权码）登录跳转；未配置返回 400 |
| GET | `/api/auth/sso/callback` | SSO 回调：state 校验 → 换 token → userinfo → 签会话 cookie → 302 `/` |
| POST | `/api/auth/logout` | 清除会话 cookie |
| GET/PUT | `/api/auth/sso-config` | 后台查看/保存 SSO(OIDC) 配置（写 `app_settings.sso_config`，覆盖环境变量；secret 不回显） |
| GET | `/api/ops/commands` | 运维指令白名单模板（SSH / Ansible / kubectl） |
| POST | `/api/ops/runs` | 发起运维指令（低危直执 / 中危待 UI 审批 / 高危待 IM 审批） |
| GET | `/api/ops/runs` | 指令执行记录（`limit/offset` + `X-Total-Count`） |
| POST | `/api/ops/runs/{id}/approve|reject` | 中危指令审批 / 驳回 |
| GET | `/api/ops/runs/{id}/risk-approval` | 高危指令 IM 审批签名链接（确认表单 + 白名单） |
| POST | `/api/ops/runs/{id}/callback` | 外部执行器回调（HMAC 验签，回写输出与状态） |
| POST | `/api/analytics/tuning/apply` | 一键采纳调优建议（创建静默） |
| POST | `/api/integrations/zabbix/poll` | Zabbix 拉模式手动触发一次 problem.get 轮询 |
| GET | `/api/integrations/status` | 集成状态（Zabbix API / 自愈外部执行器是否配置） |
| POST | `/api/remediation/plans/{id}/callback` | M3 外部执行器回调执行结果（HMAC-SHA256 验签，头 X-Signature） |
| GET | `/api/remediation/plans/{id}/risk-approval?decision=approve|reject&token=...` | 高危动作 IM 人工审批链接（HMAC 签名 + 过期时间） |
| GET | `/api/security/history` | 安全评分历史（posture 计算时落快照，1 小时内合并） |
| GET | `/api/maintenance/retention` | 数据保留预览（超期记录计数） |
| POST | `/api/maintenance/prune` | 清理超期 audit/changes/ai_reports/security_snapshots |
| POST | `/api/remediation/plans` | 生成自愈计划（白名单动作；incident_id 或 asset_ids） |
| GET | `/api/remediation/plans` | 计划列表（status / incident_id 过滤，待审批优先） |
| GET | `/api/remediation/plans/{id}` | 计划详情（含动作、预检、回滚、结果） |
| POST | `/api/remediation/plans/{id}/approve` `/reject` | L1 审批 / 驳回 |
| POST | `/api/remediation/plans/{id}/record-result` | 回填执行结果（L0 人工 / M3 回调复用） |
| POST | `/api/ai/reports` | 生成 AI 报告（asset_health / incident_fault） |
| GET | `/api/ai/reports` | 报告历史（type / target_id 过滤） |
| GET/DELETE | `/api/ai/reports/{id}` | 报告详情 / 删除 |
| GET/POST/PUT/DELETE | `/api/runbooks`、`/api/runbooks/{id}` | Runbook 管理 |
| GET | `/api/settings` | 规则/采集器/LLM/通知状态 |
| POST | `/api/settings/rules/reload` | 热加载 RCA 规则 |
| POST | `/api/settings/notify/test` | 发送测试通知 |
| GET | `/api/audit` | 操作审计 |
| POST | `/api/demo/seed` | 加载 Demo 数据（2 集群 5 告警） |

## 通知渠道配置

```bash
NOTIFY_ENABLED=true
NOTIFY_PROVIDER=feishu        # feishu | dingtalk | slack | webhook
NOTIFY_WEBHOOK_URL=https://open.feishu.cn/open-apis/bot/v2/hook/<your-hook-id>
NOTIFY_SECRET=<your-signing-secret>  # 飞书/钉钉机器人加签密钥
NOTIFY_MIN_SEVERITY=critical  # 低于该级别不推送
```

新 Incident 创建、Incident 全部告警恢复时自动推送；`POST /api/settings/notify/test` 立即验证渠道连通性。

## 目录

- `backend/app/api/routes.py`: HTTP API
- `backend/app/services/incident_engine.py`: 聚合/RCA/Runbook 匹配
- `backend/app/services/rule_loader.py`: YAML 规则加载与评估
- `backend/app/services/evidence_collectors.py`: 证据采集器
- `backend/app/services/llm_adapter.py`: LLM 摘要
- `backend/app/services/notifier.py`: 通知渠道（飞书/钉钉/Slack/Webhook）
- `backend/app/services/asset_service.py`: 资产纳管 / 巡检 / 图谱 / 告警桥接 / 运维 AI
- `backend/app/api/asset_routes.py`: 资产相关路由
- `backend/app/services/change_service.py`: 变更关联（时间窗匹配 / 证据 / 置信度加权）
- `backend/app/services/governance_service.py`: 静默/抑制/告警质量统计
- `backend/app/services/ai_report_service.py`: AI 报告（资产巡检 / 故障复盘，LLM + 模板双路径）
- `backend/app/services/remediation_service.py`: 故障自愈（白名单 / 计划生成 / 审批 / 回填）
- `backend/app/api/remediation_routes.py`: 自愈路由
- `backend/app/services/security_service.py`: 安全态势（基线检查 / 安全告警 / TLS 巡检）
- `backend/app/api/insight_routes.py`: 历史趋势 / 安全态势路由
- `backend/app/rules/inhibit_rules.yaml`: 本地告警抑制规则
- `backend/tests/`: 冒烟测试 — smoke 40 / assets 28 / changes 27 / governance 34 / ai_reports 37 / remediation 43 / insights 32 / p2 22 / auth 11 / integrations 34 / p3 24 / channels 27 / risk_approval 36 / improvements 29 项
- `backend/app/rules/rca_rules.yaml`: RCA 规则
- `frontend/index.html`: 单页 Web 大盘

## 告警接入示例

```yaml
receivers:
  - name: 'aiops-artisan'
    webhook_configs:
      - url: 'http://<host>:8081/api/webhook/alertmanager'
        send_resolved: true
route:
  receiver: 'aiops-artisan'
```

## 路线图

- [x] 规则引擎 YAML 化 + 热加载
- [x] Runbook 匹配与管理
- [x] 证据采集器（Prometheus/Loki/K8s/demo）
- [x] LLM Adapter + 降级
- [x] 接入配置 + 审计日志
- [x] 通知渠道（飞书/钉钉/Slack/Webhook）
- [x] 多集群过滤与分布视图、告警 resolved 闭环、复盘导出
- [x] 云资产管理：资产纳管 / 资产图谱 / 指标巡检 / 资产告警桥接 Incident / 运维 AI 报告
- [x] 变更关联（Change Correlation）：变更事件登记、故障前时间窗匹配、RCA 规则 + 置信度加权
- [x] 告警治理：静默/维护窗口、抑制规则、误报反馈、噪声排行与误报率
- [x] AI 报告中心：资产健康巡检报告、事件故障复盘报告（LLM + 模板降级、历史落库）
- [x] 故障自愈 M2：计划生成（白名单/风险/预检/回滚）+ 审批/驳回 + L0 结果回填 + 自愈中心页面
- [x] 历史趋势（事件/告警/MTTR + 指标趋势 + 点击下钻 + CSV 导出）与安全态势（基线自检/安全告警/TLS 巡检/评分历史）
- [x] 入站 Webhook 共享密钥（X-Webhook-Token）+ 数据保留清理 + a11y 焦点陷阱
- [ ] 故障自愈 M3：外部执行通道（webhook + HMAC 回调）
- [ ] RBAC / SSO


## 开发者工具

```bash
# 前端 ID 一致性检查（app.js 里 $('id') 必须都有对应 DOM）
python3 scripts/check_frontend.py

# SQLite 在线备份（保留最近 14 份到 backups/）
python3 scripts/backup_db.py
python3 scripts/backup_db.py --keep 30

# Docker / Helm 验证
docker compose build && docker compose up -d && curl -s http://127.0.0.1:8081/api/health && docker compose down
helm template aiops-artisan deploy/helm/aiops-artisan

# 鉴权链路（AUTH_ENABLED=true + API_TOKEN 时写接口需 X-API-Token）
cd backend && python3 tests/test_auth.py
```

- 操作人身份：`.env` 的 `OPERATOR_NAME`（默认 `user`）会贯穿审批/驳回/反馈/审计 actor；前端顶栏显示当前操作人，审批/回填请求会自动携带
- 鉴权开启后前端在「系统设置 → 接入配置」填写 X-API-Token，保存在浏览器 localStorage，所有请求自动带 `X-API-Token`


## 多监控源接入（Webhook Adapter）

`POST /api/webhooks/{source}`，source ∈ `alertmanager | zabbix | grafana | aliyun | generic`。
适配器位于 `backend/app/integrations/adapters/`，统一产出 `NormalizedAlert` 后复用同一条入库链路
（去重 / 静默 / 抑制 / 事件聚合 / RCA / Runbook / 通知 / 恢复自动收敛）；`alerts.source` 记录来源。

| 来源 | 配置方式 |
| --- | --- |
| alertmanager | 已有 `/api/webhook/alertmanager`；Prometheus/Thanos/Mimir/VictoriaMetrics 原生支持 |
| zabbix | 告警媒介类型 = Webhook（JS HttpRequest POST 到 `/api/webhooks/zabbix`），需传 `triggerid/event_value/host/trigger/severity/tags`；兼容 `problems.get` 批量结构 |
| grafana | Contact point → Webhook → `/api/webhooks/grafana`（payload 与 Alertmanager 同构，alertname 缺失回退 annotations.title） |
| aliyun | CloudMonitor 报警规则 → 通知方式 Webhook → `/api/webhooks/aliyun`（`alertState OK→resolved`，level 1→critical / 2→warning / 3-4→info） |
| generic | 扁平对象 `{alertname,severity,service,cluster,status,...}` 或 `{"alerts":[...]}` |

鉴权：`WEBHOOK_SECRET` 设置后所有入站需带 `X-Webhook-Token` 头；`AUTH_ENABLED` 时还需 `X-API-Token`。

系统设置 → 接入配置 → 「多监控源接入」卡片：每个源的 URL（一键复制）、样例 payload、今日/累计/错误条数与最近接收状态。
入站记录写在 `inbound_webhook_logs` 表（source / status / result / 截断后的 raw_json）。


## P3：Zabbix 拉模式 / 证据采集 / 自愈外部执行通道

- **Zabbix 拉模式**（`app/services/zabbix_service.py`）：配置 `ZABBIX_API_URL` + `ZABBIX_API_TOKEN`（或 `ZABBIX_API_USER/PASSWORD`）后，启动后台轮询 `problem.get`（`ZABBIX_POLL_INTERVAL` 秒，默认 60）；问题消失的告警自动合成 resolved 事件关闭 Incident；也可 `POST /api/integrations/zabbix/poll` 手动触发
- **Zabbix 证据采集**：证据收集器新增 `zabbix`，按告警 host 调 `item.get` 取最近有值的监控项（lastvalue）写入证据
- **自愈 M3 外部执行通道**：`REMEDIATION_MODE=executable` + `REMEDIATION_EXECUTOR_URL` 时，计划审批通过后自动 POST 给外部执行器（带 `X-Signature` HMAC-SHA256，密钥 `REMEDIATION_SIGNING_SECRET`），计划状态置 `executing`；执行器回调 `POST /api/remediation/plans/{id}/callback`（同样验签）写入结果，动作全部完成自动 `succeeded`


## 高危动作人工审批（飞书 / 钉钉 / 企微）

- `REMEDIATION_MODE=executable` 的计划里，`risk=high` 的动作在 UI 审批后不会被投递，而是生成一条带签名和过期时间的审批消息，通过已配置的通知渠道发出（`NOTIFY_PROVIDER` 支持 `feishu | dingtalk | wecom | slack | webhook`）
- 消息里包含两个链接：`通过` / `驳回` → `GET /api/remediation/plans/{id}/risk-approval?decision=...&token=...`
  · 链接签名密钥 `RISK_APPROVAL_SECRET`（回退 `REMEDIATION_SIGNING_SECRET` / 内置默认），有效期 `RISK_APPROVAL_TTL_MINUTES`（默认 30 分钟），外链地址由 `PUBLIC_BASE_URL` 决定
  · 通过：高危动作 `manual_required → approved`，若配置了外部执行器则立刻二次投递（event=`remediation.execute.high_risk`）
  · 驳回：高危动作 `→ skipped`；若计划里没有其他未完成动作，计划状态置 `rejected`
  · 低/中危动作在 UI 审批阶段照常先投递，不被高危动作阻塞
- 计划详情（自愈中心）展示「高危动作审批」状态行：待 IM 审批 / 已通过 / 已驳回 + 渠道 + 决定时间


## 工程化与运维（CI / 冒烟 / 指标 / 备份）

- **CI**（`.github/workflows/ci.yml`）：backend-tests（全部 `tests/test_*.py`）、frontend-static（`check_frontend.py` + `node --check`）、frontend-smoke（Playwright Chromium 起真实后端跑冒烟）、docker-build（构建镜像 + 容器 health/metrics 冒烟）
- **本地一键回归**：`bash scripts/run_tests.sh`（加 `WITH_SMOKE=1` 同时跑前端冒烟）
- **前端冒烟**：`scripts/frontend_smoke.py`（Playwright，22 项：10 个视图、事件抽屉开合、趋势/拓扑 SVG、拓扑无横向滚动、设置页渠道路由/入站/保留/Token 区块；本机可 `CHROME_PATH=...` 复用系统 Chrome）
- **平台指标**：`GET /metrics`（Prometheus 文本格式）：uptime / 事件按状态 / 告警按 source+status / 入站 webhook 按 source+status / 自愈计划按状态 / AI 报告数 / 通知渠道启用数 / Zabbix 轮询时间与错误数 / SQLite 文件大小
- **备份定时化**：`scripts/install_backup_schedule.sh --install` 写入用户 crontab（每日 03:00 跑 `scripts/backup_db.py --keep 14`，日志到 `backups/backup.log`）；`--print` 查看、`--remove` 卸载

## 通知多渠道 + 路由（飞书 / 钉钉 / 企微 / Slack / Webhook）

- 渠道存库 `notification_channels`，API：`GET/POST /api/notify/channels`、`PUT/DELETE /api/notify/channels/{id}`、`POST /api/notify/channels/{id}/test`
- 每个渠道可配置：`provider`、`webhook_url`、`secret`（加签）、`min_severity`、`clusters`（逗号或 *）、`services`、`events`（firing/resolved/risk_approval）、`enabled`
- 路由：事件触发时按 `event → min_severity → cluster → service` 过滤启用的渠道，多渠道路由并行发送；DB 无渠道时回落 .env 单渠道旧配置
- 系统设置 → 通知渠道：渠道卡片列表（启停/级别/集群/服务/事件/加签状态）+ 新增/编辑弹窗 + 发送测试 + 删除

## 高危动作人工审批（强化）

- IM 审批链接改为两步：`GET /risk-approval?...&token=...` 只展示确认表单（含高危动作清单），填写「审批人标识」后 `POST /risk-approval/confirm` 才生效
- 一次性 token：提交后 `token_used=true`，重复 GET 显示已处理，重复 POST 返回 409
- 审批人白名单：`RISK_APPROVAL_APPROVERS`（逗号分隔，大小写不敏感）；不在白名单 → 403 并写审计 `remediation.risk_approval_denied`
- 留痕：`decided_by`（填写的审批人）、`decided_ip`、`decided_ua`、`comment`；`decided_by` 同步写入计划的驳回人/审批信息


## 改进批次：预检 / Webhook 签名 / 复盘沉淀 / 误报回流 / LLM 联调

- **自愈预检真正执行**（`app/services/precheck_service.py`）：派发前对动作执行真实检查——`params.precheck_urls` HTTP 探活（2xx/3xx 通过）、资产类动作查最新指标、回滚类查近期变更；`fail` 的动作被拦截转 `manual_required`（output 写「预检未通过…」），其余照常投递；`plan.result.precheck` / `precheck_blocked` 留痕；`POST /api/remediation/plans/{id}/precheck` 可手动跑
- **入站 Webhook HMAC 签名 + 防重放**：`WEBHOOK_SIGNING_SECRET` 配置后，`/api/webhooks/*` 与 `/api/webhook/alertmanager` 要求 `X-Timestamp` + `X-Signature`（`hex(HMAC_SHA256(secret, f"{ts}.{raw_body}"))`，兼容 `sha256=` 前缀），时间窗默认 ±300s（`WEBHOOK_TIMESTAMP_TOLERANCE`），签名去重防重放（409）；未配签名时回落旧 `X-Webhook-Token` 共享密钥模式
- **复盘自动沉淀 + 相似事件**：事件解决（手动或自动收敛）时自动写「相似历史事件」证据并生成 `[自动复盘] 服务 · 根因` Runbook 草稿（幂等）；`GET /api/incidents/{id}/similar` 按同服务+3/同根因+2/同集群+1 打分；事件抽屉显示「相似历史事件」卡片可点击跳转
- **误报反馈回流**：`GET /api/analytics/tuning-suggestions` 按 (service, alertname) 聚合误报反馈：≥2 次生成 `silence_draft`（24h 静默草稿），noise/duplicate 单次生成 `threshold_advice`；告警质量页新增「调优建议」区，一键采纳创建静默（`POST /api/analytics/tuning/apply`）
- **LLM 真实联调**：`scripts/llm_eval.py` 对比模板降级与本地 Ollama（OpenAI 兼容）报告生成，结果写 `docs/llm-live-eval.md`；修复推理模型兼容（`<think>` 段剥离、严格 JSON 提示 + 自动重试一次、宽松必需键、短 content_md 自动补结构化章节）
  - 实测：deepseek-r1:1.5b → fallback=False / 937 字 / 13s；deepseek-r1:7b → fallback=False / 1364 字 / 58s（模板 974 字 / 2ms）
  - 使用：`LLM_MODEL=deepseek-r1:7b python3 scripts/llm_eval.py`


## 运维指令（SSH / Ansible / kubectl 演示闭环）

- 模板白名单 `backend/app/rules/ops_commands.yaml`：6 个模板 —— `disk_usage` / `check_disk_inode` / `service_status`（ssh 只读，low）、`k8s_pods`（kubectl 只读，low）、`restart_pod`（kubectl 写，medium）、`restart_service`（ansible，high）
- 流程：参数注入校验（目标/参数仅字母数字与 `_ . : @ / -`）→ 预检（白名单/目标格式/注入防护/执行通道）→ 风险分级
  - low：自动通过并执行
  - medium：`pending_approval`，UI 点「通过 / 驳回」后执行
  - high：不发普通审批，生成 `ns=ops-risk` HMAC 签名链接（确认页填审批人 + 白名单 + 一次性 token，10 分钟有效），通过回调执行；未配置通知渠道时列表提供「模拟 IM 审批」（仅 `sent=false` 可用）
- 执行：未配 `OPS_EXECUTOR_URL` 时走内置**演示模拟器**（输出首行标注「演示模拟执行器」，按模板返回仿真 stdout，`simulated=true`）；配置后通过 `executor_service.post_signed` HMAC 派发 `event=ops.command` 给外部执行器（AWX / ansible-runner / JumpServer / Jenkins），外部执行完 `POST /api/ops/runs/{id}/callback`（`X-Signature = HMAC-SHA256(REMEDIATION_SIGNING_SECRET, raw_body)`）回写输出
- 留痕：审计 `ops.run.create|approve|reject|execute`、`ops.risk_approval_requested|approved|rejected|denied`；带 `incident_id` 时写入事件证据（`type=action, source=ops_runner`）
- 前端「运维指令」页：模板表（发起弹窗支持目标/参数/关联事件）+ 执行记录表（详情弹窗含命令、预检、高危审批、输出；中危通过/驳回；高危演示模拟审批）
- 测试：`backend/tests/test_ops.py` 48 项（含注入校验、三档风险、链接表单/白名单/重放 409、证据、审计、外部执行器 + 回调验签）


### 本机 ansible-runner worker（真实 ansible-playbook 演示）

- 前置：本机已装 `ansible-playbook`（brew）与 `ansible-runner`（`pip install --user ansible-runner`）
- 开启：`OPS_LOCAL_ANSIBLE=true`（`OPS_ANSIBLE_TIMEOUT` 默认 60s）；开启后 type=ansible 的模板（如 `restart_service`）不再走模拟器，而是由 `app/services/ansible_worker.py` 调 `ansible_runner.run(playbook, inventory=localhost ansible_connection=local, extravars=params)` 真实执行
- 演示 playbook `app/playbooks/restart_service.yml`：真实运行的 ansible 任务（assert 校验服务名 / 创建目录 / 写演练标记 `/tmp/aiops-artisan-ansible/restart_<service>.log` / debug 输出），**不真正执行 systemctl restart**；`ssh/sshd/launchd` 等核心服务被 assert 拦截（run 失败）
- 输出：`[本机 ansible-runner worker]` 头 + artifact 目录 + ansible stdout（PLAY RECAP）；artifact 留存在 `backend/.ansible_runs/run_<id>/`
- 执行器字段：`executor = simulator | local_ansible | external`；生产可把同一 playbook 交给 AWX / 远端 ansible-runner（配置 `OPS_EXECUTOR_URL` 切换）


## 登录页（SSO + DEMO 演示模式）

- 前端首次访问先显示全屏登录页（`index.html #loginScreen`）：两个入口 —— 「SSO 登录（provider）」与「以 DEMO 演示模式进入」；顶栏「退出登录」清除会话回登录页
- **DEMO 模式**：`POST /api/auth/demo-login` 签发 HMAC 会话（`session_service.make_session(sub="demo", name="演示用户", role="demo")`，默认 12h），同时写 HttpOnly cookie `aiops_session` + 返回 token（前端存 `localStorage.aiops_session`，请求自动带 `Authorization: Bearer`）；审计 `auth.demo_login`
- **SSO（通用 OIDC 授权码，适配 Authing 等）**：配 `SSO_AUTHORIZE_URL / SSO_TOKEN_URL / SSO_USERINFO_URL / SSO_CLIENT_ID (+SSO_CLIENT_SECRET / SSO_REDIRECT_URI / SSO_SCOPES / SSO_PROVIDER)` 后按钮启用；`/api/auth/sso/start` → 302 IdP（HMAC state 10min 过期）→ `/api/auth/sso/callback` 校验 state、`exchange_code()` 换 token + userinfo → 会话 cookie（role=sso）→ 302 `/`；失败 302 `/?sso_error=state_invalid|code_missing|exchange_failed`，前端登录页显示错误；未配置时按钮禁用并提示缺哪些环境变量
- 接口鉴权配合：`AUTH_ENABLED=true` 时 `require_token` 接受 `X-API-Token` 服务 token，或登录会话（`Authorization: Bearer <session>` / `aiops_session` cookie）；`AUTH_ENABLED=false` 时接口保持开放（仅前端登录门禁，`LOGIN_PAGE_ENABLED=false` 可跳过登录页）
- 测试：`tests/test_login.py` 24 项（config/me、DEMO 登录 cookie+Bearer、服务 token、过期/篡改 401、logout、SSO start 重定向/state 校验/callback 成功与失败、审计）；前端冒烟 27 项（登录页 → 点 DEMO 进入 → 退出）


## 运维闭环扩展模块（值班 / 变更窗口 / SLO-SLA / 巡检 / 知识检索 / IM 快捷操作 / 周期报告）

- **值班调度与升级**（`oncall_service.py`）：`oncall_shifts` 排班（起止时间 UTC + 联系人）、`escalation_policies`（steps `[{after_minutes, notify}]`）；`POST /api/oncall/escalate/run` 对 open 事件自动分配当前值班人、按等待时长逐级升级（`incidents.assignee/escalated_level` + evidence + 审计 `oncall.escalated` + 通知 event=escalation），幂等；`GET /api/oncall/now`、`GET/POST/DELETE /api/oncall/shifts|policies`
- **变更窗口与发布冻结**（`change_window_service.py`）：`change_windows`（kind=freeze 禁止写 / window 允许写窗口；scope=all 或服务名列表）；写类运维指令（readonly=false）创建前校验、自愈计划审批（含高危 IM 审批）校验 —— 冻结命中返回 400/409 并审计 `ops.blocked_window` / `remediation.blocked_window`；只读指令不受限；`CHANGE_WINDOW_ENFORCE=true` 时还要求处于活动 window；CRUD `/api/change-windows` + `/status`
- **SLO / SLA 指标统计**（`slo_service.py`）：`slos` 表（service / availability_target / mtta_target_min / mttr_target_min / window_days）；`GET /api/sla/overview?days=30` 返回 overall（可用性=100×(1-事件未解决时长/窗口时长) 估算、MTTA（首次 acknowledged 证据）、MTTR、SLA 达成率、错误预算/燃烧率）、slos 明细（status ok/at_risk/breached）、services 维度、daily 趋势；`GET /api/sla/export?days=30` CSV
- **定时巡检**（`inspection_service.py`）：`inspection_plans`（仅允许 readonly 指令模板 + threshold 参数 + interval_minutes）、`inspection_runs`；`POST /api/inspections/plans/{id}/run` 复用 `ops_service.create_run` 执行 → 输出百分比 ≥ threshold 判异常 → 经 `ingest_normalized_alerts(source="inspection")` 自动建事件（cluster=inspection）并记录 incident_id；`POST /api/inspections/run-due` 跑到期计划
- **知识检索**（`knowledge_service.py`）：`GET /api/knowledge/search?q=` 本地中文二元分词 + BM25 排序，覆盖 Runbook / 历史事件 / AI 报告 / 成功运维指令，返回 score 与 snippet
- **知识库 AI 问答（RAG）**（`knowledge_service.answer` + `POST /api/knowledge/chat`）：检索 top 文档拼上下文调 LLM（`llm_adapter.chat_messages`，复用后台 LLM 配置），返回 `answer` + `citations`（来源编号/类型/链接）+ `results`；支持最多 3 轮 history（非法 role 丢弃、单条截断 1000 字）；LLM 未启用/失败自动降级 `{ok:false, fallback:true, results:[...]}`（HTTP 200）；`KB_AI_ENABLED` 总开关（默认关，未启用 503）、每 IP 10 分钟 `KB_AI_MAX_PER_10MIN`（默认 20）限流 429 + nginx `artisan_ai` 限速（10r/m burst 3）；前端「知识检索 → AI 问答」tab（多轮消息、引用 chips、降级展示检索结果）；审计 `knowledge.chat` / `knowledge.chat_rate_limited`
- **IM 快捷操作（双向交互）**（`im_service.py`）：`GET /api/incidents/{id}/im-links` 生成 HMAC 签名链接（ns=im-action，24h，ack/resolve）；`GET/POST /api/incidents/{id}/im-action(/confirm)` 为两步确认页（填操作人）→ ack 写 `incident acknowledged via IM` 证据 / resolve 走稳定收敛与复盘沉淀；审计 `incident.im_ack|im_resolve`
- **周期运行报告**（`report_service.py`）：`GET /api/reports/periodic?days=7` Markdown + stats（SLO/SLA、事件、指令、巡检、审计、风险建议）；`GET /api/reports/periodic/export?days=7&format=pdf|md`（PDF 用 reportlab + STSong-Light，需 `pip install --user reportlab`）
- 前端：导航新增「值班调度」「SLA 与 SLO」「定时巡检」「知识检索」；自愈中心顶部新增「变更窗口与发布冻结」面板；AI 报告页新增「周期运行报告」弹窗（PDF/Markdown 下载）。知识检索页 tabs 为「统一搜索 | AI 问答」，Runbook 管理为页面下方默认收起的折叠区块（点击标题栏展开，搜索结果 / AI 引用 / `#runbooks` 旧链接自动展开并滚动）；SLA 与 SLO 页为 KPI 四卡 + SLO 卡片（可用性 / MTTA / MTTR / SLA 达成率 / 错误预算 5 个指标小格）+ 服务维度 5 列表（可用性带迷你条）
- 测试：`tests/test_modules.py` 59 项；全量 `backend/tests/test_*.py` 25 套（`bash scripts/run_tests.sh` 一键回归，含 PG 集成 `test_pg_integration.py`，无 `PG_TEST_URL` 时 SKIP）+ 前端静态检查 + 冒烟 `scripts/frontend_smoke.py`（Playwright，`WITH_SMOKE=1`）


## 补齐项（体验/安全/运维缝隙）

- **变更窗口表单改本地时区**：弹窗输入 `datetime-local`（浏览器本地时区）→ JS `localInputToUtc()` 转 UTC 存储；列表用 `fmtTimeTip` 显示本地时间 + hover UTC
- **定时巡检后台调度**：`INSPECTION_POLL_INTERVAL>0` 时 `main.py` startup 起循环（默认 60s；本地实例已带 60s 启动）执行 `inspection_service.run_due`；也可 cron 调 `POST /api/inspections/run-due`
- **IM 快捷操作链接嵌入告警通知**：`notifier.notify_incident` 在 firing/ack 通知正文末尾附「确认认领 / 标记解决」签名链接；token 一次性（`im_action_uses` 表，重复 GET/POST 409「链接已使用」）；对已 ack 事件重复 ack 幂等不再重复写证据
- **保留清理覆盖新表**：`maintenance_service` prune 新增 `ops_runs`、`inspection_runs`、`change_windows`（按 end_at）、`oncall_shifts`（按 end_at）、`im_action_uses`
- **演示数据重置 / 备份恢复**：`scripts/reset_demo.py [--yes]`（默认预览，执行前自动 backup_db；清事务/演示表，保留 SLO、窗口、渠道、SSO、资产、审计、Runbook）；`scripts/restore_db.py <backup> [--yes]`（先 `PRAGMA integrity_check`，恢复前自动备份现库）
- **DEMO 权限提示**：`.env.example` 加注释——本地演示 operator、对外/生产建议 `DEMO_ROLE=viewer`


## 逻辑加固（流程/安全/口径修复）

- **读鉴权门禁**：`AUTH_ENABLED=true` 时除 `/api/auth/*`、`/api/health` 外所有 `GET /api/*` 需登录会话或服务 token（匿名读审计/报告/指令输出/知识库一律 401，审计 `auth.unauthorized`）；入站 webhook 配了 `WEBHOOK_SIGNING_SECRET` 后只验签不再要求 X-API-Token（`webhook_auth`）
- **默认密钥**：`SESSION_SECRET` / `RISK_APPROVAL_SECRET` 未配置时由 `app/core/runtime_secrets.py` 生成随机密钥存 `backend/.runtime_secrets.json`（0600），移除硬编码默认值；多实例需显式配同一密钥
- **DEMO 安全默认**：`DEMO_ROLE` 默认 `viewer`（本地演示设 `operator`）；`demo-approve` 模拟高危审批需 `DEMO_RISK_BYPASS=true` 显式开启
- **统一写前复查**：运维指令在创建、审批（`/approve`）、IM 审批确认、演示审批、执行入口统一复查发布冻结/变更窗口；执行加锁 + 状态机（pending_approval→approved→running→succeeded/failed/failed 终态不可重复执行，重复调用报错）
- **回调防重放与状态约束**：`used_callback_sigs` 表记录已用签名重复 409；仅 `running` 状态可回写输出
- **审批并发锁**：ops/自愈 IM 审批确认加进程锁，防止同链接并发双执行
- **巡检恢复关闭**：巡检正常时发同 fingerprint `resolved` 告警，自动收敛对应巡检事件（修复只开不关）
- **升级通知失败不推进**：通知 sent=false 时保持 `escalated_level` 下轮重试；`ack` 未解决事件也纳入升级
- **SLO 口径统一**：MTTA 未确认 = 不达标（与 SLA 达成率一致）；可用性 downtime 改时间区间并集（并发事件不重复扣减）；服务维度统计加 `target_source: slo|default`
- **事件重开冷却**：`INCIDENT_REOPEN_COOLDOWN_MINUTES`（默认 5）内同源复发重开原事件并写「事件重开」证据，超时新建
- **预检真实探测**：`OPS_PRECHECK_PROBE=true` 时 ssh 模板做 TCP 可达探测，失败 400「预检未通过」；`OPS_SSH_PROBE_PORT` 默认 22；关闭时标注“仅格式校验”
- **其它**：IM 链接接口校验事件存在/静默（404/400）；后台巡检/升级循环加非阻塞锁避免重叠；前端深链不存在事件（404）提示并关闭抽屉；401/403 审计 `auth.unauthorized`
- 测试：全量 `backend/tests/test_*.py` 25 套（`bash scripts/run_tests.sh`）+ 前端冒烟 `scripts/frontend_smoke.py`
