# Roadmap

AIOps Artisan 当前是 `v0.2.x` 演示原型，目标是逐步做成一个可自部署、可演示、可扩展的 AIOps 参考平台。欢迎认领下面任何一项（开 issue 或在对应 issue 下留言）。

## v0.2 — 真实执行与接入

- [ ] AWX / Ansible Tower 执行器适配器（发起 job、状态轮询、回调）
- [ ] Jenkins 适配器（buildWithParameters 触发、构建状态同步、失败事件入库）
- [ ] Terraform 执行器（plan → 审批 → apply 两阶段，plan 摘要回传）
- [ ] Prometheus Alertmanager 之外的真实监控源：Zabbix、云监控 API
- [ ] 真实通知渠道配置向导（Webhook 签名验证、测试发送）
- [ ] 真实 OIDC / SSO IdP 联调文档与示例

## v0.3 — 数据与规模

- [x] PostgreSQL 支持（Alembic 迁移，启动自动升级；已落地）
- [ ] 异步任务队列（执行指令 / 报告生成后台 worker + 重试）
- [ ] 资源级 API Key scope（只读、按模块、按环境）
- [x] `/metrics` 自监控 + 日志结构化（基础指标与健康检查已落地）
- [ ] 并发与压测报告

## v0.4 — 体验与生态

- [ ] SSE / WebSocket 实时推送
- [ ] 英文 README 与英文界面
- [ ] 更多 Rule / Runbook 模板库
- [ ] 插件化规则与数据源 SDK
- [ ] 多租户 / 多集群视图

## 非目标

- 不存储生产凭据、不直接执行生产写操作（坚持外部执行通道 + 审批 + 审计）
- 不做「模型一句话改生产」类功能
- 不以替代成熟监控 / ITSM 产品为目标，定位是闭环参考实现与演示/二次开发底座
