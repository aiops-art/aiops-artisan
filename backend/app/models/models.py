from datetime import datetime
from sqlalchemy import String, Text, DateTime, Integer, ForeignKey, JSON, Float, Boolean
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    title: Mapped[str] = mapped_column(String(255))
    severity: Mapped[str] = mapped_column(String(32), default="warning")
    status: Mapped[str] = mapped_column(String(32), default="open")  # open/ack/resolved
    service: Mapped[str] = mapped_column(String(128), default="unknown")
    cluster: Mapped[str] = mapped_column(String(128), default="default")
    namespace: Mapped[str] = mapped_column(String(128), default="default")
    alert_count: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    silenced: Mapped[bool] = mapped_column(Boolean, default=False)
    root_cause: Mapped[str] = mapped_column(String(255), default="unknown")
    confidence: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str] = mapped_column(Text, default="")
    suggestion: Mapped[str] = mapped_column(Text, default="")
    assignee: Mapped[str | None] = mapped_column(String(128), nullable=True)
    escalated_level: Mapped[int] = mapped_column(Integer, default=0)

    alerts: Mapped[list["Alert"]] = relationship(back_populates="incident", cascade="all, delete-orphan")
    evidences: Mapped[list["Evidence"]] = relationship(back_populates="incident", cascade="all, delete-orphan")


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    fingerprint: Mapped[str] = mapped_column(String(128), index=True)
    source: Mapped[str] = mapped_column(String(64), default="alertmanager")
    status: Mapped[str] = mapped_column(String(32), default="firing")
    severity: Mapped[str] = mapped_column(String(32), default="warning")
    alertname: Mapped[str] = mapped_column(String(128), default="unknown")
    service: Mapped[str] = mapped_column(String(128), default="unknown")
    cluster: Mapped[str] = mapped_column(String(128), default="default")
    namespace: Mapped[str] = mapped_column(String(128), default="default")
    instance: Mapped[str] = mapped_column(String(255), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text, default="")
    starts_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    labels_json: Mapped[str] = mapped_column(Text, default="{}")
    raw_json: Mapped[str] = mapped_column(Text, default="{}")
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"), nullable=True, index=True)
    silenced: Mapped[bool] = mapped_column(Boolean, default=False)
    suppressed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    incident: Mapped[Incident | None] = relationship(back_populates="alerts")


class Evidence(Base):
    __tablename__ = "evidences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    incident_id: Mapped[int] = mapped_column(ForeignKey("incidents.id"), index=True)
    type: Mapped[str] = mapped_column(String(64), default="alert")  # alert/metric/log/k8s/rule
    content: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    incident: Mapped[Incident] = relationship(back_populates="evidences")


class Runbook(Base):
    __tablename__ = "runbooks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    service: Mapped[str] = mapped_column(String(128), default="*")
    symptom: Mapped[str] = mapped_column(String(255), default="")
    steps_md: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    action: Mapped[str] = mapped_column(String(128))
    target: Mapped[str] = mapped_column(String(255), default="")
    actor: Mapped[str] = mapped_column(String(128), default="system")
    role: Mapped[str] = mapped_column(String(32), default="")
    source_ip: Mapped[str] = mapped_column(String(64), default="")
    request_id: Mapped[str] = mapped_column(String(64), default="")
    result: Mapped[str] = mapped_column(String(32), default="ok")
    before_json: Mapped[str] = mapped_column(Text, default="")
    after_json: Mapped[str] = mapped_column(Text, default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Asset(Base):
    """云基础设施资产（云资产管理模块资产模型）。"""
    __tablename__ = "assets"

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    service: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    region: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(64), default="Running")
    spec: Mapped[str | None] = mapped_column(String(255), nullable=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    cms_namespace: Mapped[str | None] = mapped_column(String(128), nullable=True)
    cms_dimension_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    group_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    discovered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    discovered_by_source: Mapped[str] = mapped_column(String(64), default="aliyun-api")
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False)


class CmsMetric(Base):
    __tablename__ = "cms_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), index=True)
    namespace: Mapped[str] = mapped_column(String(128), default="")
    metric_name: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(String(32), default="%")
    synthetic: Mapped[bool] = mapped_column(Boolean, default=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class AssetAlert(Base):
    """资产业务告警（区别于 Alertmanager 原始 Alert 表；同时会桥接进 Incident 引擎）。"""
    __tablename__ = "asset_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id"), index=True)
    asset_name: Mapped[str] = mapped_column(String(255), default="")
    asset_service: Mapped[str] = mapped_column(String(64), default="")
    severity: Mapped[str] = mapped_column(String(32), default="warning", index=True)
    metric: Mapped[str] = mapped_column(String(64), default="")
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    message: Mapped[str] = mapped_column(Text, default="")
    cms_alert_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    triggered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ScanJob(Base):
    __tablename__ = "scan_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="running")
    scanner_count: Mapped[int] = mapped_column(Integer, default=0)
    region_count: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ChangeEvent(Base):
    """变更事件（发布 / 配置 / 扩缩容），用于故障与变更关联（Change Correlation）。"""
    __tablename__ = "change_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    source: Mapped[str] = mapped_column(String(64), default="manual")   # jenkins | gitlab | argocd | manual
    service: Mapped[str] = mapped_column(String(128), default="*", index=True)
    cluster: Mapped[str] = mapped_column(String(128), default="*", index=True)
    env: Mapped[str] = mapped_column(String(32), default="prod")
    version: Mapped[str] = mapped_column(String(128), default="")
    operator: Mapped[str] = mapped_column(String(128), default="")
    summary: Mapped[str] = mapped_column(String(512), default="")
    url: Mapped[str] = mapped_column(String(512), default="")
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)



class ConfigVersion(Base):
    """Config/rule version history for diff, rollback, audit."""
    __tablename__ = "config_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    kind: Mapped[str] = mapped_column(String(64), index=True)
    resource_id: Mapped[str] = mapped_column(String(128), default="", index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    action: Mapped[str] = mapped_column(String(32), default="update")
    actor: Mapped[str] = mapped_column(String(128), default="system")
    reason: Mapped[str] = mapped_column(String(255), default="")
    ticket: Mapped[str] = mapped_column(String(128), default="")
    before_text: Mapped[str] = mapped_column(Text, default="")
    after_text: Mapped[str] = mapped_column(Text, default="")
    diff_text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Silence(Base):
    """静默 / 维护窗口：命中的告警照常入库可查，但不通知、在证据链标注。"""
    __tablename__ = "silences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    kind: Mapped[str] = mapped_column(String(32), default="silence")  # silence | maintenance
    service: Mapped[str] = mapped_column(String(128), default="*")
    cluster: Mapped[str] = mapped_column(String(128), default="*")
    alertname: Mapped[str] = mapped_column(String(128), default="*")
    severity: Mapped[str] = mapped_column(String(32), default="*")
    reason: Mapped[str] = mapped_column(String(512), default="")
    created_by: Mapped[str] = mapped_column(String(128), default="system")
    starts_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    ends_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class IncidentFeedback(Base):
    """告警质量反馈：有效 / 误报，用于规则与噪声治理。"""
    __tablename__ = "incident_feedback"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    incident_id: Mapped[int] = mapped_column(Integer, index=True)
    verdict: Mapped[str] = mapped_column(String(32), default="true_positive")  # true_positive | false_positive
    reason: Mapped[str] = mapped_column(String(128), default="")
    comment: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(128), default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AIReport(Base):
    """AI 报告（资产健康巡检 / 事件故障复盘）。模板降级也落库，便于追溯。"""
    __tablename__ = "ai_reports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    type: Mapped[str] = mapped_column(String(64), index=True)        # asset_health | incident_fault
    target_type: Mapped[str] = mapped_column(String(32), default="none")
    target_id: Mapped[str] = mapped_column(String(128), default="", index=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    content_md: Mapped[str] = mapped_column(Text, default="")
    structured: Mapped[dict] = mapped_column(JSON, default=dict)
    model: Mapped[str] = mapped_column(String(128), default="")
    provider: Mapped[str] = mapped_column(String(64), default="")
    fallback: Mapped[bool] = mapped_column(Boolean, default=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(64), default="user")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class RemediationPlan(Base):
    """故障自愈计划（L0 建议 / L1 受控执行）。平台永不直接执行，执行走审批 + 外部通道。"""
    __tablename__ = "remediation_plans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    asset_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    title: Mapped[str] = mapped_column(String(255), default="")
    issue: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(32), default="advice")     # advice | executable
    status: Mapped[str] = mapped_column(String(32), default="draft", index=True)
    # draft | pending_approval | approved | rejected | executing | succeeded | failed | cancelled
    summary: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(128), default="user")
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejected_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    rejected_reason: Mapped[str] = mapped_column(String(512), default="")
    executed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    fallback: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class RemediationAction(Base):
    __tablename__ = "remediation_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("remediation_plans.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer, default=0)
    action_key: Mapped[str] = mapped_column(String(64), default="manual")
    action_name: Mapped[str] = mapped_column(String(255), default="")
    target: Mapped[str] = mapped_column(String(255), default="")
    risk: Mapped[str] = mapped_column(String(16), default="low")         # low | medium | high
    executable: Mapped[bool] = mapped_column(Boolean, default=False)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    precheck: Mapped[list] = mapped_column(JSON, default=list)
    rollback: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="pending")
    # pending | approved | executing | done | failed | skipped | manual_required
    output: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SecuritySnapshot(Base):
    """安全态势评分快照（每次 posture 计算后写入，1 小时内合并为一条）。"""
    __tablename__ = "security_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    score: Mapped[int] = mapped_column(Integer, default=0)
    pass_count: Mapped[int] = mapped_column(Integer, default=0)
    warn_count: Mapped[int] = mapped_column(Integer, default=0)
    fail_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class InboundWebhookLog(Base):
    """入站 Webhook 接收日志：排查各监控源推送/鉴权/解析问题。"""
    __tablename__ = "inbound_webhook_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    source: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(16), default="ok")   # ok | error | rejected
    result: Mapped[str] = mapped_column(String(255), default="")
    raw_json: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class NotificationChannel(Base):
    """通知渠道（多渠道 + 路由）：按 severity / cluster / service / event 分流到飞书/钉钉/企微/slack/webhook。"""
    __tablename__ = "notification_channels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    provider: Mapped[str] = mapped_column(String(32), default="feishu")   # feishu | dingtalk | wecom | slack | webhook
    webhook_url: Mapped[str] = mapped_column(String(1024), default="")
    secret: Mapped[str] = mapped_column(String(256), default="")
    min_severity: Mapped[str] = mapped_column(String(16), default="info")
    clusters: Mapped[str] = mapped_column(String(512), default="*")       # 逗号分隔，* 或空 = 不限
    services: Mapped[str] = mapped_column(String(512), default="*")
    events: Mapped[str] = mapped_column(String(256), default="firing,resolved,risk_approval")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class OpsRun(Base):
    """运维指令执行记录（模板化、白名单、可审计）。"""
    __tablename__ = "ops_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    template_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    type: Mapped[str] = mapped_column(String(32), default="ssh")      # ssh | ansible | kubectl | terraform | http
    target: Mapped[str] = mapped_column(String(255), default="")
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    command_rendered: Mapped[str] = mapped_column(Text, default="")
    risk: Mapped[str] = mapped_column(String(16), default="low")      # low | medium | high
    readonly: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="pending_approval")
    # pending_approval | running | succeeded | failed | rejected | blocked
    requested_by: Mapped[str] = mapped_column(String(128), default="")
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    rejected_reason: Mapped[str] = mapped_column(String(512), default="")
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id"), nullable=True, index=True)
    precheck_result: Mapped[dict] = mapped_column(JSON, default=dict)
    risk_approval: Mapped[dict] = mapped_column(JSON, default=dict)
    output: Mapped[str] = mapped_column(Text, default="")
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    simulated: Mapped[bool] = mapped_column(Boolean, default=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class AppSetting(Base):
    """运行时配置覆盖（key/value JSON），例如登录页 SSO 配置；优先于环境变量。"""
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class OnCallShift(Base):
    __tablename__ = "oncall_shifts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    schedule_name: Mapped[str] = mapped_column(String(128), default="default")
    user_name: Mapped[str] = mapped_column(String(128), default="")
    contact: Mapped[str] = mapped_column(String(255), default="")
    start_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class EscalationPolicy(Base):
    __tablename__ = "escalation_policies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(128), default="default")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    steps: Mapped[list] = mapped_column(JSON, default=list)  # [{after_minutes, notify}]
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class ChangeWindow(Base):
    """变更窗口 / 发布冻结（kind=window 允许变更的窗口；kind=freeze 冻结期禁止写操作）。"""
    __tablename__ = "change_windows"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(16), default="freeze")  # freeze | window
    scope: Mapped[str] = mapped_column(String(128), default="all")   # all | 服务名/目标名（支持 * 通配）
    start_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    end_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    reason: Mapped[str] = mapped_column(String(512), default="")
    created_by: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Slo(Base):
    __tablename__ = "slos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    service: Mapped[str] = mapped_column(String(128), default="*")
    availability_target: Mapped[float] = mapped_column(Float, default=99.9)
    mtta_target_min: Mapped[int] = mapped_column(Integer, default=5)
    mttr_target_min: Mapped[int] = mapped_column(Integer, default=30)
    window_days: Mapped[int] = mapped_column(Integer, default=30)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class InspectionPlan(Base):
    __tablename__ = "inspection_plans"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    template_id: Mapped[str] = mapped_column(String(64), default="disk_usage")
    target: Mapped[str] = mapped_column(String(128), default="")
    params: Mapped[dict] = mapped_column(JSON, default=dict)      # 模板参数 + threshold（异常阈值，默认 90）
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class InspectionRun(Base):
    __tablename__ = "inspection_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    plan_id: Mapped[int] = mapped_column(Integer, index=True)
    plan_name: Mapped[str] = mapped_column(String(128), default="")
    template_id: Mapped[str] = mapped_column(String(64), default="")
    target: Mapped[str] = mapped_column(String(128), default="")
    ops_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="ok")  # ok | anomaly | failed
    summary: Mapped[str] = mapped_column(String(512), default="")
    output: Mapped[str] = mapped_column(Text, default="")
    incident_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)


class ImActionUse(Base):
    """IM 快捷操作签名 token 一次性使用记录。"""
    __tablename__ = "im_action_uses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    incident_id: Mapped[int] = mapped_column(Integer, index=True)
    action: Mapped[str] = mapped_column(String(32), default="")
    token: Mapped[str] = mapped_column(Text, default="")
    used_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class UsedCallbackSig(Base):
    """外部执行器回调签名防重放记录。"""
    __tablename__ = "used_callback_sigs"
    sig: Mapped[str] = mapped_column(String(128), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
