# AI 报告 / 故障报告 / 故障自愈 — 设计文档

> 适用：AIOps Artisan Copilot 状态：待评审后实施
> 原则：LLM 只在「判断与文字输出」节点介入；平台永不直接持有生产执行权限；所有 AI 输出可降级、可追溯、可审计。

---

## 1. 模块定位与边界

| 模块 | 解决什么问题 | 输入 | 输出 | 是否写生产 |
|------|--------------|------|------|-----------|
| AI 报告（资产健康巡检） | 87 项资产、指标、告警靠人肉看不过来，固定模板报告缺乏针对性 | 资产清单 + 最新指标 + 活跃资产告警 + 近 7 天事件/变更统计 | health_score、风险清单、优化建议（Markdown + 结构化） | 否 |
| 故障报告（Incident 复盘） | 复盘靠手写，时间线/影响/根因/行动项格式不统一，漏项多 | Incident + 告警 + 证据链 + 近期变更 + Runbook 命中 + 相似历史事件 | 故障复盘报告（时间线、MTTD/MTTA/MTTR、根因、影响、行动项草稿） | 否 |
| 故障自愈（Remediation） | 简单重复故障（Pod 重启、扩容、磁盘清理）仍要人工登录处理 | 告警/事件 + 资产指标 + 证据链 + Runbook | 处置计划 → 人工审批 → 外部通道执行 → 回执入审计 | 仅通过受控通道，默认不执行 |

**明确不做（红线）**：
- 本平台不存 kubeconfig / 云 AK / 生产密码，不直连生产执行。
- 不做「LLM 一句话直接改生产」；所有可执行动作必须走白名单 + 预检 + 人工审批 + 外部执行通道 + 可回滚 + 审计。
- 不承诺自动判断正确率；证据不足必须显式标注置信度与不确定性。

---

## 2. 公共底座：AI Report Hub（统一报告中心）

### 2.1 数据模型

```
ai_reports
  id            PK
  type          TEXT   asset_health | incident_fault | remediation_plan
  target_type   TEXT   asset | incident | plan | none
  target_id     TEXT   可选（asset_id / incident_id / plan_id）
  title         TEXT
  content_md    TEXT   Markdown 正文（前端展示 / 导出）
  structured    JSON   结构化结果（见各模块 schema）
  model         TEXT   LLM 模型名，模板降级时为空
  provider      TEXT
  fallback      BOOL   是否模板降级（true 表示 LLM 未启用或失败）
  duration_ms   INT    生成耗时
  created_by    TEXT   user / scheduler / api
  created_at    DATETIME
```

### 2.2 服务层 `app/services/ai_report_service.py`

```
generate_report(db, type, target) -> AIReport
  1. 组装 context（按模块裁剪：资产≤60、告警≤15、证据≤20、变更≤5）
  2. 若 LLM 可用 → chat(system, user) → JSON 解析 + 校验（失败则回退模板）
  3. 若不可用/失败 → 模板渲染（fallback=true，注明原因，零 token）
  4. 落库 ai_reports + audit("ai.report.generate", ...)
```

### 2.3 接口

| Method | Path | 说明 |
|--------|------|------|
| POST | `/api/ai/reports` | body：`{type, target_id?, params?}` → 生成并返回 report |
| GET | `/api/ai/reports?type=&target_id=&limit=` | 历史报告列表（不含 content 全文） |
| GET | `/api/ai/reports/{id}` | 单份报告详情 |
| DELETE | `/api/ai/reports/{id}` | 删除（admin） |

统一 LLM 配置继续用现有环境变量：`LLM_ENABLED / LLM_PROVIDER / LLM_BASE_URL / LLM_MODEL / LLM_API_KEY / LLM_TIMEOUT`。

---

## 3. 模块一：AI 报告（资产健康巡检）

**结构化输出**

```json
{
  "health_score": 86,
  "summary": "整体健康，2 项 ECS 内存告警需关注",
  "risk_items": [
    {"asset_id": "mock-ecs-han00", "severity": "critical", "metric": "mem", "value": 91.3,
     "threshold": 88, "issue": "内存超阈值", "suggestion": "排查泄漏或扩容"}
  ],
  "capacity_notes": ["…"],
  "recommendations": ["…"],
  "scope": {"assets": 14, "alerts": 2, "window_days": 7}
}
```

**模板降级（零 token）**：现状 `asset_service.ai_asset_report` 的模板报告逻辑迁移进来，保持输出一致。

**触发**：手动（首页按钮 / API）；可选定时（后续 M3 接 APScheduler，每日 1 次）。

---

## 4. 模块二：故障报告（Incident 复盘）

**输入**：incident 基本信息、alerts、evidences（含 change/silence/suppressed/notify）、近期变更、命中的 Runbook、同 service 历史事件（最多 5 条摘要）。

**自动计算的指标**（不靠 LLM）：
- MTTD：首条告警触发 → 首次证据/首条动作
- MTTA：告警触发 → ack 时间（`status=ack` 或 `assigned_at`，后续 on-call 模块提供）
- MTTR：告警触发 → `resolved_at`（或现在 - started_at 未解决）

**结构化输出**

```json
{
  "title": "…",
  "severity_assessment": "影响面判断",
  "impact": "影响服务/集群/用户面",
  "timeline": [{"ts": "...", "event": "..."}],
  "root_cause_ai": "根因（含置信度说明）",
  "change_correlation": "是否疑似变更引入 + 依据",
  "response_review": "处置过程评价（做得好的 / 可改进的）",
  "action_items": [
    {"title": "为 checkout-api 增加内存 limit 与 HPA", "priority": "high", "type": "prevention", "owner": null}
  ],
  "similar_incidents": [{"id": 12, "title": "…", "resolved_at": "…"}],
  "metrics": {"mttd_sec": 0, "mtta_sec": null, "mttr_sec": null}
}
```

**导出一致**：`GET /api/incidents/{id}/report` 保留（纯规则 Markdown，零 token）；AI 版走 `/api/ai/reports`，`content_md` 可直接下载/复制。

---

## 5. 模块三：故障自愈（Remediation）

### 5.1 模式与边界

| 级别 | 行为 | 配置 |
|------|------|------|
| L0 建议（默认） | 只生成计划（动作/目标/风险/预检/回滚/影响），人工照单执行后在页面回填结果 | `REMEDIATION_MODE=advice` |
| L1 受控执行 | 计划 → 人工审批（approve）→ 平台通过外部执行通道下发（webhook/Jenkins）→ 回调写回结果 | `REMEDIATION_EXECUTOR=webhook` + `REMEDIATION_EXECUTOR_URL` + `REMEDIATION_EXECUTOR_SECRET` |
| L2 自动执行 | 仅白名单低风险动作 + 预检通过 + 事件级别/静默条件满足时自动审批执行 | 本期不做，仅预留策略字段 |

### 5.2 动作白名单（LLM 只能输出白名单内的 action_key）

| key | 含义 | 风险 | 是否允许 L1 执行 |
|-----|------|------|------------------|
| `restart_pod` | 重启异常 Pod / 滚动重启 | low | 是 |
| `scale_up` | 扩容副本 / 升配规格 | low | 是 |
| `rollback_deploy` | 回滚最近一次发布 | medium | 是（需确认变更关联） |
| `clear_disk` | 清理日志/临时文件/扩容卷 | low | 是 |
| `drain_node` | 驱逐节点业务 Pod | medium | 是 |
| `restore_config` | 恢复上一版配置 | medium | 是 |
| `scale_down` / `delete_resource` / `db_change` / `failover` | 缩容、删除、库变更、主备切换 | high | 否（仅建议） |

模型输出若不在白名单 → 该动作标记 `manual_required`，不可执行。

### 5.3 数据模型

```
remediation_plans
  id, incident_id?, asset_id?, title, issue, mode(advice|executable),
  status(draft|pending_approval|approved|rejected|executing|succeeded|failed|cancelled),
  summary, created_by, approved_by, approved_at, rejected_by, rejected_at,
  executed_at, result JSON, fallback BOOL, created_at

remediation_actions
  id, plan_id, seq, action_key, action_name, target, risk(low|medium|high),
  params JSON, precheck JSON[], rollback, status(pending|approved|executing|done|failed|skipped),
  output, started_at, finished_at
```

### 5.4 接口

| Method | Path | 说明 |
|--------|------|------|
| POST | `/api/ai/remediation/plan` | body `{incident_id? , asset_ids?, issue?}` → 生成计划（模板/LLM）存库 |
| GET | `/api/ai/remediation/plans?status=&incident_id=` | 列表 |
| GET | `/api/ai/remediation/plans/{id}` | 详情（含 actions + 关联 incident） |
| POST | `/api/ai/remediation/plans/{id}/approve` | 审批（记录审批人；L1 才可继续执行） |
| POST | `/api/ai/remediation/plans/{id}/reject` | 驳回（需理由） |
| POST | `/api/ai/remediation/plans/{id}/execute` | L1：仅 approved + executor 已配置 → 下发外部通道 |
| POST | `/api/ai/remediation/plans/{id}/record-result` | L0：人工执行后回填结果（每个 action 的 done/failed + output） |
| POST | `/api/ai/remediation/callback` | 外部执行通道回调（HMAC 验签，更新 action/plan 状态 + 写审计 + 事件证据） |

### 5.5 执行通道（L1）约定

- 平台只发「执行请求」JSON：`{plan_id, actions:[{action_key,target,params}], callback_url, issuer}`，带 `X-Signature: sha256=HMAC(secret, body)`。
- 外部执行器（Jenkins job / Ansible / 自研 runner）执行完 POST 回 `callback_url`，同样签名。
- 平台不存任何生产凭据；执行器由外部系统管理。
- 执行全程写 `audit_logs` + 写回 Incident 证据链（type="action" / "remediation"）。

---

## 6. 前端设计

- **事件详情抽屉**：
  - 「生成故障报告」按钮 → 结果在抽屉内「报告」区块渲染（Markdown 预览）+ 复制/下载 md + 历史报告入口
  - 「生成自愈计划」按钮 → 计划面板（动作清单 / 风险徽标 / 预检 / 回滚），L1 时显示「审批通过 / 驳回 / 执行」按钮
- **资产中心**：
  - 顶部「生成巡检报告」走统一报告中心（保留原面板），新增「历史报告」入口
  - 资产详情弹窗可「对该资产生成诊断报告」
- **新增「报告中心」**（或放在设置页 Tab）：按类型/时间筛选、查看、下载
- 所有 AI 输出带 `AI / 模板降级` 徽标，并显示模型名与耗时（透明，不隐瞒）

---

## 7. 安全 / 成本 / 可观测

- 鉴权：所有写操作依赖 `require_token`（AUTH_ENABLED）；报告读取开放（内网），可后续加角色。
- 审计事件：`ai.report.generate`、`remediation.plan`、`remediation.approve`、`remediation.reject`、`remediation.execute`、`remediation.callback`。
- Token 控制：报告按需生成；上下文裁剪（12000 字符上限）；LLM 未启用时 0 token；记录 duration_ms 与 fallback。
- 幂等：同一事件可重复生成报告（新版本存库，不覆盖）；计划执行 `execute` 幂等（已 executing 直接返回）。

---

## 8. 实施分期

| 期 | 内容 | 交付验收 |
|----|------|----------|
| **M1** | 公共底座 ai_reports + `/api/ai/reports` + AI 报告 / 故障报告（模板 + LLM 双路径）+ 前端报告展示与历史 | 单测覆盖生成/降级/历史/审计；页面可生成并查看 |
| **M2** | 自愈数据模型 + 计划生成（白名单校验）+ 审批/驳回 + L0 结果回填 + 前端计划面板 | 计划→审批→回填全链路测试 |
| **M3** | 外部执行通道（webhook + HMAC 回调）+ 可选定时巡检报告 | 模拟执行器本地回调测试 |

---

## 9. 验收用例（M1+M2）

1. LLM 关闭：三类报告均能生成（fallback=true，模板），不报错、无外网依赖
2. LLM 开启且 mock 返回：结构化字段齐全、content_md 渲染、model/provider 记录
3. 报告历史：按 type/target 过滤正确；删除权限
4. 自愈计划：LLM/模板输出的非法 action_key 被拒绝 → 标记 manual_required；高风险动作不可执行
5. 状态机：draft → pending_approval → approved → executing → succeeded/failed；非法跳转 400
6. L1 未配置 executor 时 execute → 400/提示；配置后 mock executor 收到签名请求 + 回调更新状态
7. 审计：以上动作全部落 audit_logs
```
