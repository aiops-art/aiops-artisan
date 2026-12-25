from datetime import datetime
from pydantic import BaseModel, Field


class EvidenceOut(BaseModel):
    id: int
    type: str
    content: str
    source: str
    created_at: datetime

    class Config:
        from_attributes = True


class AlertOut(BaseModel):
    id: int
    fingerprint: str
    source: str
    status: str
    severity: str
    alertname: str
    service: str
    cluster: str
    namespace: str
    instance: str
    summary: str
    description: str
    starts_at: datetime
    ends_at: datetime | None
    incident_id: int | None

    class Config:
        from_attributes = True


class IncidentOut(BaseModel):
    id: int
    title: str
    severity: str
    status: str
    service: str
    cluster: str
    namespace: str
    alert_count: int
    started_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None = None
    root_cause: str
    confidence: int
    silenced: bool = False
    summary: str
    suggestion: str
    alerts: list[AlertOut] = []
    evidences: list[EvidenceOut] = []

    class Config:
        from_attributes = True


class IncidentListOut(BaseModel):
    id: int
    title: str
    severity: str
    status: str
    service: str
    cluster: str
    namespace: str
    alert_count: int
    started_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None = None
    root_cause: str
    confidence: int
    silenced: bool = False

    class Config:
        from_attributes = True


class AlertmanagerAlert(BaseModel):
    status: str = "firing"
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    startsAt: datetime | None = None
    endsAt: datetime | None = None
    generatorURL: str | None = None
    fingerprint: str | None = None


class AlertmanagerWebhook(BaseModel):
    receiver: str | None = None
    status: str | None = None
    alerts: list[AlertmanagerAlert] = Field(default_factory=list)
    groupLabels: dict[str, str] = Field(default_factory=dict)
    commonLabels: dict[str, str] = Field(default_factory=dict)
    commonAnnotations: dict[str, str] = Field(default_factory=dict)
    externalURL: str | None = None
    version: str | None = None
    groupKey: str | None = None


class RunbookIn(BaseModel):
    name: str
    service: str = "*"
    symptom: str = ""
    steps_md: str = ""


class RunbookOut(RunbookIn):
    id: int
    created_at: datetime

    class Config:
        from_attributes = True


class AuditLogOut(BaseModel):
    id: int
    action: str
    target: str
    actor: str
    role: str = ""
    source_ip: str = ""
    request_id: str = ""
    result: str = "ok"
    before_json: str = ""
    after_json: str = ""
    detail: str
    created_at: datetime

    class Config:
        from_attributes = True


class CollectRequest(BaseModel):
    incident_id: int


class LLMAnalyzeRequest(BaseModel):
    incident_id: int


class AssetReportRequest(BaseModel):
    asset_ids: list[str] = Field(default_factory=list)
    prompt: str | None = None


class SelfHealRequest(BaseModel):
    asset_ids: list[str] = Field(default_factory=list)
    issue: str | None = None
    dry_run: bool = True


class ChangeEventIn(BaseModel):
    source: str = "manual"
    service: str = "*"
    cluster: str = "*"
    env: str = "prod"
    version: str = ""
    operator: str = ""
    summary: str = ""
    url: str = ""
    occurred_at: datetime | None = None
    meta: dict = Field(default_factory=dict)


class ChangeEventOut(ChangeEventIn):
    id: int
    occurred_at: datetime
    created_at: datetime

    class Config:
        from_attributes = True


class SilenceIn(BaseModel):
    kind: str = "silence"            # silence | maintenance
    service: str = "*"
    cluster: str = "*"
    alertname: str = "*"
    severity: str = "*"
    reason: str = ""
    created_by: str = ""
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    duration_minutes: int = 60


class SilenceOut(BaseModel):
    id: int
    kind: str
    service: str
    cluster: str
    alertname: str
    severity: str
    reason: str
    created_by: str
    starts_at: datetime
    ends_at: datetime
    created_at: datetime

    class Config:
        from_attributes = True


class FeedbackIn(BaseModel):
    verdict: str = "true_positive"   # true_positive | false_positive
    reason: str = ""
    comment: str = ""
    created_by: str = ""


class FeedbackOut(BaseModel):
    id: int
    incident_id: int
    verdict: str
    reason: str
    comment: str
    created_by: str
    created_at: datetime

    class Config:
        from_attributes = True


class AIReportIn(BaseModel):
    type: str = "asset_health"        # asset_health | incident_fault
    target_id: str | None = None
    params: dict = Field(default_factory=dict)


class AIReportOut(BaseModel):
    id: int
    type: str
    target_type: str
    target_id: str
    title: str
    content_md: str
    structured: dict
    model: str
    provider: str
    fallback: bool
    duration_ms: int
    created_by: str
    created_at: datetime

    class Config:
        from_attributes = True


class AIReportListOut(BaseModel):
    id: int
    type: str
    target_type: str
    target_id: str
    title: str
    model: str
    fallback: bool
    duration_ms: int
    created_at: datetime

    class Config:
        from_attributes = True


class RemediationPlanIn(BaseModel):
    incident_id: int | None = None
    asset_ids: list[str] = Field(default_factory=list)
    issue: str | None = None
    prompt: str | None = None


class RemediationActionOut(BaseModel):
    id: int
    seq: int
    action_key: str
    action_name: str
    target: str
    risk: str
    executable: bool
    params: dict
    precheck: list
    rollback: str
    reason: str
    status: str
    output: str
    started_at: datetime | None = None
    finished_at: datetime | None = None

    class Config:
        from_attributes = True


class RemediationPlanOut(BaseModel):
    id: int
    incident_id: int | None = None
    asset_id: str | None = None
    title: str
    issue: str
    mode: str
    status: str
    summary: str
    created_by: str
    approved_by: str | None = None
    approved_at: datetime | None = None
    rejected_by: str | None = None
    rejected_reason: str
    executed_at: datetime | None = None
    result: dict
    fallback: bool
    created_at: datetime
    actions: list[RemediationActionOut] = []

    class Config:
        from_attributes = True


class RemediationPlanListOut(BaseModel):
    id: int
    incident_id: int | None = None
    asset_id: str | None = None
    title: str
    mode: str
    status: str
    created_by: str
    created_at: datetime
    action_count: int = 0
    max_risk: str = "low"

    class Config:
        from_attributes = True


class ApproveIn(BaseModel):
    approved_by: str = ""
    comment: str = ""


class RejectIn(BaseModel):
    rejected_by: str = ""
    reason: str = ""


class RecordResultItem(BaseModel):
    action_id: int
    status: str = "done"        # done | failed | skipped
    output: str = ""


class RecordResultIn(BaseModel):
    items: list[RecordResultItem] = Field(default_factory=list)
    executed_by: str = ""
