from datetime import datetime, timedelta

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Response
from pydantic import BaseModel
from fastapi.responses import PlainTextResponse
from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.config import settings
from app.core.security import require_token, audit, require_role, webhook_auth
from app.models.models import (
    Incident, Alert, Runbook, Evidence, AuditLog, ChangeEvent, Silence, IncidentFeedback, AIReport,
)
from app.schemas.schemas import (
    IncidentOut, IncidentListOut, AlertOut, AlertmanagerWebhook, RunbookIn, RunbookOut,
    AuditLogOut, ChangeEventIn, ChangeEventOut, SilenceIn, SilenceOut, FeedbackIn, FeedbackOut,
    AIReportIn, AIReportOut, AIReportListOut,
)
from app.services.incident_engine import (
    ingest_alertmanager, match_runbooks, incident_to_dict, resolve_incident_manually,
)
from app.services.rule_loader import rules_info, load_rules
from app.services.evidence_collectors import collect_evidence, collectors_status
from app.services.llm_adapter import analyze_incident, is_available as llm_available
from app.services import notifier
from app.services.change_service import find_recent_changes, to_utc_naive
from app.services.governance_service import (
    active_silences, noise_analytics,
)
from app.services import ai_report_service, llm_config
from app.services import traffic_service

router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok", "app": settings.app_name}


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db)):
    total = db.query(func.count(Incident.id)).scalar() or 0
    open_count = db.query(func.count(Incident.id)).filter(Incident.status == "open").scalar() or 0
    critical = db.query(func.count(Incident.id)).filter(Incident.status != "resolved", Incident.severity == "critical").scalar() or 0
    alerts = db.query(func.count(Alert.id)).scalar() or 0
    noise_reduction = 0
    if alerts > 0 and total > 0:
        noise_reduction = round((1 - (total / alerts)) * 100)

    by_severity = {sev: cnt for sev, cnt in db.query(Incident.severity, func.count(Incident.id)).group_by(Incident.severity).all()}
    # 按集群聚合在 Python 侧做（体量小，避免方言差异）
    rows = db.query(Incident.cluster, Incident.status).all()
    agg: dict[str, dict] = {}
    for c, s in rows:
        item = agg.setdefault(c, {"cluster": c, "total": 0, "open": 0})
        item["total"] += 1
        if s != "resolved":
            item["open"] += 1
    by_cluster = sorted(agg.values(), key=lambda x: (-x["open"], -x["total"]))

    svc_rows = db.query(Incident.service, func.count(Incident.id)).group_by(Incident.service).order_by(func.count(Incident.id).desc()).limit(5).all()
    by_service = [{"service": s, "total": n} for s, n in svc_rows]

    return {
        "incidents_total": total,
        "incidents_open": open_count,
        "critical_open": critical,
        "alerts_total": alerts,
        "noise_reduction_pct": max(0, noise_reduction),
        "by_severity": by_severity,
        "by_cluster": by_cluster,
        "by_service": by_service,
    }


@router.get("/clusters")
def list_clusters(db: Session = Depends(get_db)):
    rows = db.query(Incident.cluster, Incident.status).all()
    agg: dict[str, dict] = {}
    for c, s in rows:
        item = agg.setdefault(c, {"cluster": c, "total": 0, "open": 0})
        item["total"] += 1
        if s != "resolved":
            item["open"] += 1
    return sorted(agg.values(), key=lambda x: x["cluster"])


@router.get("/incidents", response_model=list[IncidentListOut])
def list_incidents(
    status: str | None = None,
    cluster: str | None = None,
    namespace: str | None = None,
    severity: str | None = None,
    q: str | None = None,
    date: str | None = None,
    sort: str = "last_seen_at",
    order: str = "desc",
    limit: int = 200,
    offset: int = 0,
    response: Response = None,
    db: Session = Depends(get_db),
):
    query = db.query(Incident)
    if date:
        try:
            d0 = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD")
        query = query.filter(Incident.last_seen_at >= d0, Incident.last_seen_at < d0 + timedelta(days=1))
    if status:
        query = query.filter(Incident.status == status)
    if cluster:
        query = query.filter(Incident.cluster == cluster)
    if namespace:
        query = query.filter(Incident.namespace == namespace)
    if severity:
        query = query.filter(Incident.severity == severity)
    if q:
        like = f"%{q}%"
        query = query.filter(
            Incident.title.ilike(like)
            | Incident.service.ilike(like)
            | Incident.root_cause.ilike(like)
            | Incident.summary.ilike(like)
        )
    total = query.count()
    # 表头排序：severity/status 用语义顺序（critical/open 在前），其余按字段
    valid_sorts = {"last_seen_at", "started_at", "service", "severity", "status", "alert_count", "confidence"}
    sort_key = sort if sort in valid_sorts else "last_seen_at"
    ord_val = "asc" if str(order).lower() == "asc" else "desc"
    if sort_key == "severity":
        sort_col = case((Incident.severity == "critical", 0), (Incident.severity == "warning", 1), (Incident.severity == "info", 2), else_=9)
    elif sort_key == "status":
        sort_col = case((Incident.status == "open", 0), (Incident.status == "ack", 1), (Incident.status == "resolved", 2), else_=9)
    else:
        sort_col = getattr(Incident, sort_key)
    order_expr = sort_col.asc() if ord_val == "asc" else sort_col.desc()
    items = query.order_by(order_expr, Incident.last_seen_at.desc(), Incident.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 500)).all()
    if response is not None:
        response.headers["X-Total-Count"] = str(total)
    return items


@router.get("/incidents/{incident_id}", response_model=IncidentOut)
def get_incident(incident_id: int, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ = incident.alerts
    _ = incident.evidences
    return incident


@router.get("/incidents/{incident_id}/similar")
def similar_incidents(incident_id: int, limit: int = 3, db: Session = Depends(get_db)):
    """相似历史事件（同服务/同根因的已解决事件）。"""
    from app.services import postmortem_service
    inc = db.get(Incident, incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="Incident not found")
    return {"incident_id": incident_id, "similar": postmortem_service.find_similar(db, inc, limit=max(1, min(limit, 10)))}


@router.get("/incidents/{incident_id}/report", response_class=PlainTextResponse)
def incident_report(incident_id: int, db: Session = Depends(get_db)):
    """导出 Markdown 复盘报告（症状 / 影响 / 时间线 / 根因 / 建议）。"""
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    d = incident_to_dict(incident)

    def fmt(v):
        return (v or "-").replace("T", " ")[:19]

    lines = [
        f"# 事件复盘 #{d['id']}：{d['title']}",
        "",
        f"- 状态：{d['status']}",
        f"- 严重级别：{d['severity']}",
        f"- 服务：{d['service']}　集群：{d['cluster']}　命名空间：{d['namespace']}",
        f"- 首次告警：{fmt(d['started_at'])}　最近告警：{fmt(d['last_seen_at'])}",
        f"- 开始时间：{fmt(d['started_at'])}　恢复时间：{fmt(d.get('resolved_at'))}",
        f"- 关联告警数：{d['alert_count']}",
        "",
        "## 根因判断",
        "",
        f"**{d.get('root_cause') or '待确认'}**（置信度 {d.get('confidence')}%）",
        "",
        d.get("summary") or "-",
        "",
        "## 关联告警",
        "",
    ]
    for a in d.get("alerts", []):
        lines.append(f"- [{a.get('severity')}] {a.get('alertname')} · {a.get('status')} · {fmt(a.get('starts_at'))} · {a.get('summary') or a.get('description') or ''}")
    if not d.get("alerts"):
        lines.append("- 无")
    lines += ["", "## 处理时间线", ""]
    events = []
    for a in d.get("alerts", []):
        events.append((fmt(a.get("starts_at")), f"[告警] {a.get('alertname')} {a.get('summary') or ''}".strip()))
    for e in d.get("evidences", []):
        events.append((fmt(e.get("created_at")), f"[{e.get('type')}] {e.get('content')}"))
    for ts, text in sorted(events, key=lambda x: x[0]):
        lines.append(f"- {ts} {text}")
    lines += ["", "## 处置建议", "", d.get("suggestion") or "-", ""]
    audit("incident.report", str(incident_id), detail="markdown export")
    return "\n".join(lines)


@router.post("/incidents/{incident_id}/ack", response_model=IncidentOut, dependencies=[Depends(require_role("operator"))])
def ack_incident(incident_id: int, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    incident.status = "ack"
    db.add(Evidence(incident_id=incident.id, type="action", content="Incident acknowledged", source="user"))
    db.commit()
    db.refresh(incident)
    audit("incident.ack", str(incident_id))
    return incident


@router.post("/incidents/{incident_id}/resolve", response_model=IncidentOut, dependencies=[Depends(require_role("operator"))])
def resolve_incident(incident_id: int, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    resolve_incident_manually(db, incident)
    db.refresh(incident)
    audit("incident.resolve", str(incident_id))
    return incident


@router.post("/incidents/{incident_id}/collect", dependencies=[Depends(require_role("operator"))])
def collect_for_incident(incident_id: int, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    ctx = {
        "service": incident.service,
        "namespace": incident.namespace,
        "cluster": incident.cluster,
        "root_cause": incident.root_cause,
    }
    items = collect_evidence(ctx)
    for item in items:
        db.add(Evidence(incident_id=incident.id, type=item["type"], content=item["content"], source=item["source"]))
    db.commit()
    audit("evidence.collect", str(incident.id), detail=f"{len(items)} items")
    return {"added": len(items), "items": items}


@router.post("/incidents/{incident_id}/analyze", dependencies=[Depends(require_role("operator"))])
def analyze_for_incident(incident_id: int, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ = incident.alerts
    _ = incident.evidences
    payload = incident_to_dict(incident)
    res = analyze_incident(payload)
    if not res.get("fallback"):
        r = res.get("result", {})
        if r.get("summary"):
            incident.summary = r["summary"]
        if r.get("recommendation"):
            incident.suggestion = (incident.suggestion or "") + "\n\n[LLM 建议]\n" + str(r["recommendation"])
        db.add(Evidence(incident_id=incident.id, type="llm", content=str(r.get("root_cause") or "LLM 分析完成"), source="llm"))
        db.commit()
    audit("incident.analyze", str(incident.id), detail=res.get("reason", "ok"))
    return res


@router.post("/incidents/{incident_id}/notify", dependencies=[Depends(require_role("operator"))])
def notify_for_incident(incident_id: int, event: str = "firing", db: Session = Depends(get_db)):
    """手动推送一条 Incident 通知（用于测试渠道与补发）。"""
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    _ = incident.alerts
    _ = incident.evidences
    res = notifier.notify_incident(incident_to_dict(incident), event=event, force=True)
    audit("incident.notify", str(incident_id), detail=f"{event} sent={res.get('sent')} {res.get('reason', '')}")
    return res


@router.post("/incidents/{incident_id}/rescore", dependencies=[Depends(require_role("operator"))])
def rescore_incident(incident_id: int, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    from app.services.incident_engine import _rca
    alerts = db.query(Alert).filter(Alert.incident_id == incident.id).all()
    latest = sorted(alerts, key=lambda a: a.starts_at)[-1] if alerts else None
    if latest:
        root_cause, confidence, summary, suggestion = _rca(db, latest, len(alerts))
        incident.root_cause = root_cause
        incident.confidence = min(95, confidence + min(len(alerts), 10))
        incident.summary = summary
        incident.suggestion = suggestion
        for rb in match_runbooks(db, incident):
            if rb.name not in (incident.suggestion or ""):
                incident.suggestion += f"\n\n[Runbook] {rb.name}\n{rb.steps_md}"
        db.add(Evidence(incident_id=incident.id, type="rule", content=f"重算根因：{root_cause}（{incident.confidence}%）", source="rule_engine"))
        db.commit()
    return {"ok": True, "root_cause": incident.root_cause, "confidence": incident.confidence}


@router.get("/alerts", response_model=list[AlertOut])
def list_alerts(db: Session = Depends(get_db)):
    return db.query(Alert).order_by(Alert.created_at.desc()).limit(500).all()


@router.post("/changes", response_model=ChangeEventOut, dependencies=[Depends(require_role("operator"))])
def create_change(payload: ChangeEventIn, db: Session = Depends(get_db)):
    """登记一条变更（发布/配置/扩缩容），CI/CD 或人工均可推送。"""
    data = payload.model_dump()
    occurred = data.pop("occurred_at", None)
    ch = ChangeEvent(**data, occurred_at=to_utc_naive(occurred))
    db.add(ch)
    db.commit()
    db.refresh(ch)
    audit("change.create", str(ch.id), detail=f"{ch.service} {ch.version} @{ch.cluster}")
    return ch


@router.get("/changes", response_model=list[ChangeEventOut])
def list_changes(
    service: str | None = None,
    cluster: str | None = None,
    env: str | None = None,
    minutes: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
):
    q = db.query(ChangeEvent)
    if service:
        q = q.filter((ChangeEvent.service == service) | (ChangeEvent.service == "*"))
    if cluster:
        q = q.filter((ChangeEvent.cluster == cluster) | (ChangeEvent.cluster == "*"))
    if env:
        q = q.filter(ChangeEvent.env == env)
    if minutes:
        q = q.filter(ChangeEvent.occurred_at >= datetime.utcnow() - timedelta(minutes=minutes))
    return q.order_by(ChangeEvent.occurred_at.desc()).limit(min(limit, 500)).all()


@router.get("/incidents/{incident_id}/changes")
def incident_changes(incident_id: int, window: int | None = None, db: Session = Depends(get_db)):
    """返回与事件关联的近期变更（故障前 window 分钟内，匹配 service / cluster）。"""
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    ref = incident.last_seen_at or incident.started_at or datetime.utcnow()
    minutes = window if window is not None else settings.change_correlation_minutes
    changes = find_recent_changes(db, incident.service, incident.cluster, minutes=minutes, at_time=ref)
    out = []
    for c in changes:
        rows = c.__table__.columns.keys()
        item = {k: getattr(c, k) for k in rows}
        item["minutes_before"] = int(round((ref - c.occurred_at).total_seconds() / 60)) if c.occurred_at else None
        out.append(item)
    return {"window_minutes": minutes, "count": len(out), "changes": out}


# ---------------- AI 报告（资产健康巡检 / 事件故障复盘） ----------------
@router.post("/ai/reports", response_model=AIReportOut, dependencies=[Depends(require_role("operator"))])
def create_ai_report(payload: AIReportIn, db: Session = Depends(get_db)):
    """生成 AI 报告：type=asset_health（资产巡检）或 incident_fault（故障复盘，target_id=incident id）。"""
    try:
        rep = ai_report_service.run_report(db, payload.type, payload.target_id, payload.params)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit("ai.report.generate", f"{rep.type}:{rep.target_id or '-'}",
          detail=f"fallback={rep.fallback} model={rep.model or 'template'} {rep.duration_ms}ms")
    return rep


@router.get("/ai/reports", response_model=list[AIReportListOut])
def list_ai_reports(type: str | None = None, target_id: str | None = None,
                    limit: int = 50, offset: int = 0, response: Response = None,
                    db: Session = Depends(get_db)):
    q = db.query(AIReport)
    if type:
        q = q.filter(AIReport.type == type)
    if target_id:
        q = q.filter(AIReport.target_id == str(target_id))
    total = q.count()
    if response is not None:
        response.headers["X-Total-Count"] = str(total)
    return q.order_by(AIReport.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 200)).all()


@router.get("/ai/reports/{report_id}", response_model=AIReportOut)
def get_ai_report(report_id: int, db: Session = Depends(get_db)):
    rep = db.get(AIReport, report_id)
    if not rep:
        raise HTTPException(status_code=404, detail="Report not found")
    return rep


@router.delete("/ai/reports/{report_id}", dependencies=[Depends(require_role("operator"))])
def delete_ai_report(report_id: int, db: Session = Depends(get_db)):
    rep = db.get(AIReport, report_id)
    if not rep:
        raise HTTPException(status_code=404, detail="Report not found")
    db.delete(rep)
    db.commit()
    audit("ai.report.delete", str(report_id))
    return {"ok": True}


# ---------------- 静默 / 维护窗口 ----------------
@router.post("/silences", response_model=SilenceOut, dependencies=[Depends(require_role("operator"))])
def create_silence(payload: SilenceIn, db: Session = Depends(get_db)):
    """创建静默或维护窗口：命中的告警照常入库可查，但不通知。"""
    now = datetime.utcnow()
    starts = to_utc_naive(payload.starts_at) if payload.starts_at else now
    if payload.ends_at:
        ends = to_utc_naive(payload.ends_at)
    else:
        ends = starts + timedelta(minutes=max(1, payload.duration_minutes))
    if ends <= starts:
        raise HTTPException(status_code=400, detail="ends_at must be after starts_at")
    if payload.kind not in ("silence", "maintenance"):
        raise HTTPException(status_code=400, detail="kind must be silence or maintenance")
    if not (payload.reason or "").strip():
        raise HTTPException(status_code=400, detail="reason is required")
    if not payload.ends_at and not (1 <= payload.duration_minutes <= 10080):
        raise HTTPException(status_code=400, detail="duration_minutes must be 1..10080")
    if payload.severity not in ("*", "critical", "warning", "info"):
        raise HTTPException(status_code=400, detail="severity must be *, critical, warning or info")
    sl = Silence(
        kind=payload.kind, service=payload.service or "*", cluster=payload.cluster or "*",
        alertname=payload.alertname or "*", severity=payload.severity or "*",
        reason=payload.reason, created_by=payload.created_by or settings.operator_name,
        starts_at=starts, ends_at=ends,
    )
    db.add(sl)
    db.commit()
    db.refresh(sl)
    audit("silence.create", str(sl.id), detail=f"{sl.kind} svc={sl.service} cluster={sl.cluster} alert={sl.alertname} reason={sl.reason}")
    return sl


@router.get("/silences", response_model=list[SilenceOut])
def list_silences(active_only: bool = True, db: Session = Depends(get_db)):
    if active_only:
        return active_silences(db)
    return db.query(Silence).order_by(Silence.ends_at.desc()).limit(200).all()


@router.delete("/silences/{silence_id}", dependencies=[Depends(require_role("operator"))])
def delete_silence(silence_id: int, db: Session = Depends(get_db)):
    sl = db.get(Silence, silence_id)
    if not sl:
        raise HTTPException(status_code=404, detail="Silence not found")
    db.delete(sl)
    db.commit()
    audit("silence.delete", str(silence_id))
    return {"ok": True}


# ---------------- 告警质量反馈 / 噪声分析 ----------------
@router.post("/incidents/{incident_id}/feedback", response_model=FeedbackOut, dependencies=[Depends(require_role("operator"))])
def submit_feedback(incident_id: int, payload: FeedbackIn, db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if not incident:
        raise HTTPException(status_code=404, detail="Incident not found")
    if payload.verdict not in ("true_positive", "false_positive"):
        raise HTTPException(status_code=400, detail="verdict must be true_positive or false_positive")
    fb = db.query(IncidentFeedback).filter(IncidentFeedback.incident_id == incident_id).first()
    if fb:
        fb.verdict = payload.verdict
        fb.reason = payload.reason
        fb.comment = payload.comment
        fb.created_by = payload.created_by or settings.operator_name
        fb.created_at = datetime.utcnow()
    else:
        fb = IncidentFeedback(
            incident_id=incident_id, verdict=payload.verdict, reason=payload.reason,
            comment=payload.comment, created_by=payload.created_by or settings.operator_name,
        )
        db.add(fb)
    db.commit()
    db.refresh(fb)
    audit("incident.feedback", str(incident_id), detail=f"{fb.verdict} {fb.reason}")
    return fb


@router.get("/incidents/{incident_id}/feedback", response_model=FeedbackOut | None)
def get_feedback(incident_id: int, db: Session = Depends(get_db)):
    return db.query(IncidentFeedback).filter(IncidentFeedback.incident_id == incident_id).first()


@router.get("/analytics/noise")
def analytics_noise(days: int = 7, db: Session = Depends(get_db)):
    from app.services import noise_reducer
    d = max(1, min(days, 90))
    res = noise_analytics(db, days=d)
    res["similarity_clusters"] = noise_reducer.cluster_alerts(db, days=d)
    res["feedback_weights"] = noise_reducer.feedback_weights(db, days=d)
    return res


from app.api.webhook_routes import verify_webhook_signature as _verify_webhook_signature  # noqa: E402


@router.post("/webhook/alertmanager", dependencies=[Depends(webhook_auth), Depends(_verify_webhook_signature)])
def alertmanager_webhook(payload: AlertmanagerWebhook, x_webhook_token: str | None = Header(default=None),
                         db: Session = Depends(get_db)):
    if not settings.webhook_signing_secret and settings.webhook_secret and x_webhook_token != settings.webhook_secret:
        raise HTTPException(status_code=401, detail="Invalid or missing X-Webhook-Token")
    res = ingest_alertmanager(db, payload)
    from app.api.webhook_routes import record_inbound
    record_inbound(db, "alertmanager", "ok",
                   f"created={res['created_alerts']} deduped={res['deduped_alerts']} resolved={res['resolved_alerts']}",
                   payload.model_dump(mode="json"))
    audit("webhook.alertmanager", detail=f"created={res['created_alerts']} deduped={res['deduped_alerts']}")
    return res


@router.get("/runbooks", response_model=list[RunbookOut])
def list_runbooks(db: Session = Depends(get_db)):
    return db.query(Runbook).order_by(Runbook.created_at.desc()).all()


@router.post("/runbooks", response_model=RunbookOut, dependencies=[Depends(require_role("operator"))])
def create_runbook(payload: RunbookIn, db: Session = Depends(get_db)):
    rb = Runbook(**payload.model_dump())
    db.add(rb)
    db.commit()
    db.refresh(rb)
    from app.services import config_version_service as cvs
    snap = payload.model_dump()
    cvs.record(db, kind="runbook", resource_id=str(rb.id), action="create", actor="operator",
               before_text="", after_text=str(snap), reason="", ticket="")
    audit("runbook.create", rb.name, after=snap)
    return rb


@router.put("/runbooks/{runbook_id}", response_model=RunbookOut, dependencies=[Depends(require_role("operator"))])
def update_runbook(runbook_id: int, payload: RunbookIn, db: Session = Depends(get_db)):
    rb = db.get(Runbook, runbook_id)
    if not rb:
        raise HTTPException(status_code=404, detail="Runbook not found")
    before = {"name": rb.name, "service": rb.service, "symptom": rb.symptom, "steps_md": rb.steps_md}
    for k, v in payload.model_dump().items():
        setattr(rb, k, v)
    db.commit()
    db.refresh(rb)
    from app.services import config_version_service as cvs
    after = {"name": rb.name, "service": rb.service, "symptom": rb.symptom, "steps_md": rb.steps_md}
    cvs.record(db, kind="runbook", resource_id=str(rb.id), action="update", actor="operator",
               before_text=str(before), after_text=str(after), reason="", ticket="")
    audit("runbook.update", rb.name, before=before, after=after)
    return rb


class RunbookRollbackIn(BaseModel):
    version: int
    reason: str = ""
    ticket: str = ""


@router.get("/runbooks/{runbook_id}/versions", dependencies=[Depends(require_role("operator"))])
def list_runbook_versions(runbook_id: int, limit: int = 50, db: Session = Depends(get_db)):
    if not db.get(Runbook, runbook_id):
        raise HTTPException(status_code=404, detail="Runbook not found")
    from app.services import config_version_service as cvs
    items = cvs.list_versions(db, kind="runbook", resource_id=str(runbook_id), limit=limit)
    return {"items": [cvs.to_dict(v) for v in items]}


@router.post("/runbooks/{runbook_id}/rollback", dependencies=[Depends(require_role("admin"))])
def rollback_runbook(runbook_id: int, payload: RunbookRollbackIn, db: Session = Depends(get_db)):
    rb = db.get(Runbook, runbook_id)
    if not rb:
        raise HTTPException(status_code=404, detail="Runbook not found")
    from app.services import config_version_service as cvs
    v = cvs.get_version(db, kind="runbook", version=payload.version, resource_id=str(runbook_id))
    if not v:
        raise HTTPException(status_code=404, detail="version not found")
    import ast
    try:
        snap = ast.literal_eval(v.after_text or "{}")
        if not isinstance(snap, dict):
            raise ValueError("bad snapshot")
    except Exception:
        raise HTTPException(status_code=400, detail="历史版本快照不可解析")
    before = {"name": rb.name, "service": rb.service, "symptom": rb.symptom, "steps_md": rb.steps_md}
    for k in ("name","service","symptom","steps_md"):
        if k in snap:
            setattr(rb, k, snap[k])
    db.commit(); db.refresh(rb)
    after = {"name": rb.name, "service": rb.service, "symptom": rb.symptom, "steps_md": rb.steps_md}
    cvs.record(db, kind="runbook", resource_id=str(rb.id), action="rollback", actor="admin",
               before_text=str(before), after_text=str(after), reason=payload.reason, ticket=payload.ticket)
    audit("runbook.rollback", rb.name, detail=f"to v{payload.version}", before=before, after=after, result="ok")
    return rb


@router.delete("/runbooks/{runbook_id}", dependencies=[Depends(require_role("operator"))])
def delete_runbook(runbook_id: int, db: Session = Depends(get_db)):
    rb = db.get(Runbook, runbook_id)
    if not rb:
        raise HTTPException(status_code=404, detail="Runbook not found")
    name = rb.name
    before = {"name": rb.name, "service": rb.service, "symptom": rb.symptom, "steps_md": rb.steps_md}
    from app.services import config_version_service as cvs
    cvs.record(db, kind="runbook", resource_id=str(rb.id), action="delete", actor="operator",
               before_text=str(before), after_text="", reason="", ticket="")
    db.delete(rb)
    db.commit()
    audit("runbook.delete", name, before=before, result="ok")
    return {"ok": True}


def _data_mode(db: Session) -> str:
    """demo：存在 mock 扫描器来源的资产；live：全部来自真实云 API。"""
    from app.models.models import Asset
    if db.query(Asset).filter(Asset.discovered_by_source == "mock-scanner").count() > 0:
        return "demo"
    return "live"


@router.get("/settings/public", dependencies=[Depends(require_role("viewer"))])
def get_settings_public(db: Session = Depends(get_db)):
    """登录后顶栏所需的最小公开设置（任意角色可读，不含引擎/通道/URL 等配置细节）。"""
    return {"operator": settings.operator_name, "data_mode": _data_mode(db), "auth_enabled": settings.auth_enabled}


@router.get("/analytics/traffic", dependencies=[Depends(require_role("operator"))])
def analytics_traffic(days: int = 7):
    """访问量统计（解析 nginx access log）：PV / UV / API / 状态码 / Top 路径与 IP（operator+）。"""
    return traffic_service.overview(days)


@router.get("/settings/llm-config", dependencies=[Depends(require_role("admin"))])
def get_llm_config():
    return llm_config.masked()


@router.put("/settings/llm-config", dependencies=[Depends(require_role("admin"))])
def put_llm_config(body: dict = Body(default={})):
    new = llm_config.save_config(body)
    audit("settings.llm_config_updated", "llm",
          detail=f"enabled={new.get('enabled')} provider={new.get('provider')} model={new.get('model')} base_url={new.get('base_url')}")
    return llm_config.masked(new, "db")


@router.post("/settings/llm-config/test", dependencies=[Depends(require_role("admin"))])
def test_llm_config(body: dict = Body(default={})):
    res = llm_config.test_connection(body or {})
    audit("settings.llm_config_tested", "llm", detail=f"ok={res.get('ok')} model={res.get('model')} latency_ms={res.get('latency_ms')}")
    return res


@router.get("/settings", dependencies=[Depends(require_role("operator"))])
def get_settings(db: Session = Depends(get_db)):
    return {
        "rules": rules_info(),
        "collectors": collectors_status(),
        "llm": {
            "enabled": llm_available(),
            "provider": llm_config.runtime_llm()["provider"],
            "model": llm_config.runtime_llm()["model"],
            "base_url": llm_config.runtime_llm()["base_url"],
        },
        "notify": {
            "enabled": settings.notify_enabled,
            "configured": notifier.is_available(),
            "provider": notifier.provider_name(),
            "min_severity": settings.notify_min_severity,
            "signed": bool(settings.notify_secret),
        },
        "auth_enabled": settings.auth_enabled,
        "incident_window_minutes": settings.incident_window_minutes,
        "cors_origins": settings.cors_origins,
        "operator": settings.operator_name,
        "data_mode": _data_mode(db),
        "webhook_secret_configured": bool(settings.webhook_secret),
        "retention_days": settings.retention_days,
    }


@router.post("/settings/rules/reload", dependencies=[Depends(require_role("admin"))])
def reload_rules():
    load_rules(force=True)
    info = rules_info()
    audit("settings.rules.reload", detail=f"{info['count']} rules")
    return info


@router.post("/settings/notify/test", dependencies=[Depends(require_role("admin"))])
def test_notify():
    res = notifier.send_message(
        "[AIOps Artisan] 通知测试",
        "这是一条来自 AIOps Artisan 的测试通知，说明通知渠道可用。",
        force=True,
    )
    audit("settings.notify.test", detail=f"sent={res.get('sent')} {res.get('reason', '')}")
    return res


@router.get("/audit", response_model=list[AuditLogOut], dependencies=[Depends(require_role("admin"))])
def list_audit(limit: int = 100, offset: int = 0, action: str = "", result: str = "", actor: str = "",
               response: Response = None, db: Session = Depends(get_db)):
    q = db.query(AuditLog)
    if action:
        q = q.filter(AuditLog.action.contains(action))
    if result:
        q = q.filter(AuditLog.result == result)
    if actor:
        q = q.filter(AuditLog.actor.contains(actor))
    total = q.count()
    if response is not None:
        response.headers["X-Total-Count"] = str(total)
    return q.order_by(AuditLog.created_at.desc()).offset(max(offset, 0)).limit(min(limit, 500)).all()


@router.get("/config-versions", dependencies=[Depends(require_role("operator"))])
def list_config_versions(kind: str = "", resource_id: str = "", limit: int = 50, db: Session = Depends(get_db)):
    q = db.query(ConfigVersion)
    if kind:
        q = q.filter(ConfigVersion.kind == kind)
    if resource_id:
        q = q.filter(ConfigVersion.resource_id == str(resource_id))
    rows = q.order_by(ConfigVersion.created_at.desc(), ConfigVersion.id.desc()).limit(min(max(limit, 1), 200)).all()
    return {"items": [
        {"id": r.id, "kind": r.kind, "resource_id": r.resource_id, "version": r.version,
         "action": r.action, "actor": r.actor, "reason": r.reason, "ticket": r.ticket,
         "created_at": r.created_at.isoformat() if r.created_at else None, "diff_text": r.diff_text or ""}
        for r in rows
    ]}


@router.get("/config-versions/{version_id}", dependencies=[Depends(require_role("operator"))])
def get_config_version(version_id: int, db: Session = Depends(get_db)):
    r = db.get(ConfigVersion, version_id)
    if not r:
        raise HTTPException(status_code=404, detail="Config version not found")
    return {"id": r.id, "kind": r.kind, "resource_id": r.resource_id, "version": r.version,
            "action": r.action, "actor": r.actor, "reason": r.reason, "ticket": r.ticket,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "diff_text": r.diff_text or "", "before_text": r.before_text or "", "after_text": r.after_text or ""}


@router.post("/demo/seed", dependencies=[Depends(require_role("admin"))])
def seed_demo(db: Session = Depends(get_db)):
    db.query(Evidence).delete()
    db.query(Alert).delete()
    db.query(Incident).delete()
    db.query(Runbook).delete()
    db.query(ChangeEvent).filter(ChangeEvent.source == "demo").delete()
    db.commit()

    runbooks = [
        Runbook(name="K8s Pod OOM 排查", service="*", symptom="OOMKilled,memory,内存",
                steps_md="1. `kubectl describe pod <pod>` 查看 Last State\n2. 看 memory metrics/limits\n3. 检查最近发布\n4. 临时调大 limit 或回滚\n5. 观察 10 分钟"),
        Runbook(name="Node NotReady 排查", service="*", symptom="node,notready,节点",
                steps_md="1. `kubectl get nodes`/`describe node`\n2. 检查 kubelet/磁盘/网络\n3. 驱逐业务 Pod\n4. 修复或替换节点"),
        Runbook(name="Checkout API 崩溃回滚", service="checkout-api", symptom="crash,pod,崩溃",
                steps_md="1. 确认 checkout-api 最近发布版本\n2. `kubectl rollout status deploy/checkout-api`\n3. 必要时 `kubectl rollout undo deploy/checkout-api`\n4. 查看错误日志签名"),
        Runbook(name="CPU 限流排查", service="*", symptom="cpu,throttl,延迟",
                steps_md="1. 查看 Top Pod/Node CPU 与 throttling\n2. 检查 requests/limits 与 HPA\n3. 扩容或限流降级"),
    ]
    for rb in runbooks:
        db.add(rb)
    db.commit()

    def _ago(minutes: int) -> str:
        return (datetime.utcnow() - timedelta(minutes=minutes)).isoformat() + "Z"

    # 一条 Demo 变更：checkout-api 在故障前约 20 分钟发布（用于演示变更关联）
    db.add(ChangeEvent(
        source="demo", service="checkout-api", cluster="prod-k8s", env="prod",
        version="v1.4.2", operator="demo-user",
        summary="checkout-api 发布 v1.4.2（支付回调逻辑调整）",
        url="https://git.example.com/checkout-api/-/releases/v1.4.2",
        occurred_at=datetime.utcnow() - timedelta(minutes=20),
    ))
    db.commit()

    sample = AlertmanagerWebhook.model_validate({
        "receiver": "aiops-artisan",
        "status": "firing",
        "alerts": [
            {
                "status": "firing",
                "labels": {"alertname": "PodCrashLoopBackOff", "severity": "critical", "service": "checkout-api", "namespace": "prod", "cluster": "prod-k8s", "pod": "checkout-api-7d8f-abc"},
                "annotations": {"summary": "checkout-api pod crash looping", "description": "Pod restarted 12 times in 10m"},
                "startsAt": _ago(10),
                "fingerprint": "demo001"
            },
            {
                "status": "firing",
                "labels": {"alertname": "HighMemoryUsage", "severity": "warning", "service": "checkout-api", "namespace": "prod", "cluster": "prod-k8s", "pod": "checkout-api-7d8f-abc"},
                "annotations": {"summary": "memory usage > 92%", "description": "possible OOM risk"},
                "startsAt": _ago(9),
                "fingerprint": "demo002"
            },
            {
                "status": "firing",
                "labels": {"alertname": "NodeNotReady", "severity": "critical", "service": "node", "namespace": "kube-system", "cluster": "prod-k8s", "node": "node-10.0.1.23"},
                "annotations": {"summary": "node not ready", "description": "kubelet stopped posting status"},
                "startsAt": _ago(5),
                "fingerprint": "demo003"
            },
            {
                "status": "firing",
                "labels": {"alertname": "DiskSpaceLow", "severity": "warning", "service": "payment-api", "namespace": "staging", "cluster": "staging-k8s", "instance": "10.20.3.11:9100"},
                "annotations": {"summary": "/data usage 91%", "description": "no space left on device risk"},
                "startsAt": _ago(12),
                "fingerprint": "demo004"
            },
            {
                "status": "firing",
                "labels": {"alertname": "HighCPUThrottling", "severity": "warning", "service": "order-worker", "namespace": "prod", "cluster": "staging-k8s", "pod": "order-worker-59c8d"},
                "annotations": {"summary": "CPU throttling > 30%", "description": "container throttled for 5m"},
                "startsAt": _ago(6),
                "fingerprint": "demo005"
            }
        ]
    })
    result = ingest_alertmanager(db, sample)
    audit("demo.seed", detail=f"{result['created_alerts']} alerts")
    return {"ok": True, **result, "runbooks": len(runbooks)}
