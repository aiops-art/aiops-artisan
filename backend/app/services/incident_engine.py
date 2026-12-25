import json
import hashlib
from datetime import datetime, timedelta
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import Alert, Incident, Evidence, Runbook
from app.schemas.schemas import AlertmanagerWebhook
from app.services.rule_loader import evaluate_rules
from app.services import notifier
from app.services.change_service import (
    CHANGE_CONFIDENCE_BOOST, apply_change_correlation, find_recent_changes, to_utc_naive,
)
from app.services.governance_service import match_inhibit, match_silence

SEVERITY_RANK = {"critical": 3, "error": 3, "warning": 2, "info": 1, "unknown": 0}


def _fingerprint(labels: dict, alertname: str, instance: str) -> str:
    base = json.dumps({"alertname": alertname, "instance": instance, "labels": labels}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(base.encode("utf-8")).hexdigest()[:16]


def _parse_dt(v: datetime | None) -> datetime:
    """统一成 UTC-naive，与 datetime.utcnow() 的比较口径一致。"""
    return to_utc_naive(v)


def _pick(labels: dict, keys: list[str], default: str = "") -> str:
    for k in keys:
        if labels.get(k):
            return str(labels[k])
    return default


def incident_to_dict(incident: Incident) -> dict:
    """序列化 Incident（含 alerts / evidences）为纯 dict，供 LLM、通知、报告使用。"""
    def _obj(o):
        return {c.name: getattr(o, c.name) for c in o.__table__.columns}

    d = _obj(incident)
    d["alerts"] = [_obj(a) for a in (incident.alerts or [])]
    d["evidences"] = [_obj(e) for e in (incident.evidences or [])]
    for k in ("started_at", "last_seen_at", "resolved_at"):
        if isinstance(d.get(k), datetime):
            d[k] = d[k].isoformat()
    for a in d["alerts"]:
        for k in ("starts_at", "ends_at", "created_at"):
            if isinstance(a.get(k), datetime):
                a[k] = a[k].isoformat()
    for e in d["evidences"]:
        if isinstance(e.get("created_at"), datetime):
            e["created_at"] = e["created_at"].isoformat()
    return d


def _rca(db, alert: Alert, recent_count: int, change_recent: bool = False) -> tuple[str, int, str, str]:
    ctx = {
        "alertname": (alert.alertname or "").lower(),
        "service": (alert.service or "").lower(),
        "text": f"{alert.alertname} {alert.summary} {alert.description}".lower(),
        "summary": (alert.summary or "").lower(),
        "description": (alert.description or "").lower(),
        "alert_count": recent_count,
        "change_recent": "true" if change_recent else "false",
    }
    root_cause, confidence, summary, suggestion, _ = evaluate_rules(ctx)
    from app.services import feedback_tuning
    confidence, adj = feedback_tuning.adjust_confidence(db, alert.service, root_cause, confidence)
    if adj["note"]:
        summary = (summary + " " + adj["note"]).strip()
    return root_cause, confidence, summary, suggestion


def match_runbooks(db: Session, incident: Incident) -> list[Runbook]:
    text = " ".join([
        incident.title or "",
        incident.root_cause or "",
        incident.summary or "",
    ]).lower()
    service = (incident.service or "").lower()
    candidates = db.query(Runbook).all()
    scored = []
    for rb in candidates:
        score = 0
        if rb.service == "*":
            score += 1
        elif rb.service and rb.service.lower() in service or service and service in rb.service.lower():
            score += 3
        else:
            continue
        symptom_tokens = [t.strip().lower() for t in (rb.symptom or "").split(",") if t.strip()]
        for tok in symptom_tokens:
            if tok in text:
                score += 4
        if score > 1 or (score == 1 and symptom_tokens):
            scored.append((score, rb))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [rb for _, rb in scored[:3]]


def _build_incident_title(alert: Alert) -> str:
    # 严重级别由列表/抽屉的徽标展示，标题不再重复 [CRITICAL] 前缀
    return f"{alert.service} / {alert.alertname}"


def _find_or_create_incident(db: Session, alert: Alert) -> tuple[Incident, bool]:
    window = datetime.utcnow() - timedelta(minutes=settings.incident_window_minutes)
    incident = (
        db.query(Incident)
        .filter(
            Incident.status != "resolved",
            Incident.service == alert.service,
            Incident.cluster == alert.cluster,
            Incident.namespace == alert.namespace,
            Incident.last_seen_at >= window,
        )
        .order_by(Incident.last_seen_at.desc())
        .first()
    )
    if incident:
        return incident, False
    # 解决后冷却期内同源复发 → 重开原事件（保留证据与历史），而不是立刻新建
    cooldown = int(getattr(settings, "incident_reopen_cooldown_minutes", 0) or 0)
    if cooldown > 0:
        since = datetime.utcnow() - timedelta(minutes=cooldown)
        prev = (
            db.query(Incident)
            .filter(Incident.status == "resolved", Incident.resolved_at >= since,
                    Incident.service == alert.service, Incident.cluster == alert.cluster,
                    Incident.namespace == alert.namespace)
            .order_by(Incident.resolved_at.desc())
            .first()
        )
        if prev:
            prev.status = "open"
            prev.resolved_at = None
            prev.last_seen_at = max(prev.last_seen_at, alert.starts_at)
            db.add(Evidence(incident_id=prev.id, type="action", source="incident_engine",
                            content="事件重开：恢复后冷却期内同一来源再次告警（保留原事件历史）"))
            return prev, False
    change_recent = bool(find_recent_changes(db, alert.service, alert.cluster, at_time=datetime.utcnow()))
    root_cause, confidence, summary, suggestion = _rca(db, alert, 1, change_recent=change_recent)
    incident = Incident(
        title=_build_incident_title(alert),
        severity=alert.severity,
        status="open",
        service=alert.service,
        cluster=alert.cluster,
        namespace=alert.namespace,
        alert_count=0,
        started_at=alert.starts_at,
        last_seen_at=alert.starts_at,
        root_cause=root_cause,
        confidence=confidence,
        summary=summary,
        suggestion=suggestion,
    )
    db.add(incident)
    db.flush()
    db.add(Evidence(incident_id=incident.id, type="rule", content=f"初始根因判断：{root_cause}（{confidence}%）", source="incident_engine"))
    return incident, True


def _refresh_incident(db: Session, incident: Incident) -> None:
    alerts = db.query(Alert).filter(Alert.incident_id == incident.id).all()
    incident.alert_count = len(alerts)
    # 所有告警都在静默期内 → 事件标记为 silenced（抑制通知）
    incident.silenced = bool(alerts) and all(getattr(a, "silenced", False) for a in alerts)
    if alerts:
        sev = max(alerts, key=lambda a: SEVERITY_RANK.get(a.severity, 0)).severity
        incident.severity = sev
        last = max(a.starts_at for a in alerts)
        incident.last_seen_at = max(incident.last_seen_at, last)
        latest = sorted(alerts, key=lambda a: a.starts_at)[-1]
        now = datetime.utcnow()
        change_recent = bool(find_recent_changes(db, incident.service, incident.cluster, at_time=now))
        root_cause, confidence, summary, suggestion = _rca(db, latest, len(alerts), change_recent=change_recent)
        incident.root_cause = root_cause
        # 确定性重算置信度：规则分 + 告警数加权 + 变更关联加权（不随刷新累加）
        boost = CHANGE_CONFIDENCE_BOOST if change_recent else 0
        incident.confidence = min(95, confidence + min(len(alerts), 10) + boost)
        incident.summary = summary
        incident.suggestion = suggestion
        incident.title = f"{latest.service} / {latest.alertname}"
        apply_change_correlation(db, incident, at_time=now)


def _handle_resolved(db: Session, item, alertname: str, fp: str, source: str = "alertmanager") -> tuple[int, set[int], list[tuple[int, str]]]:
    """处理恢复告警：不新建 Incident，关闭 firing 告警，必要时自动收敛 Incident。"""
    handled = 0
    incidents: set[int] = set()
    notify_events: list[tuple[int, str]] = []
    open_alerts = db.query(Alert).filter(Alert.fingerprint == fp, Alert.status == "firing").all()
    if not open_alerts:
        return 0, incidents, notify_events
    ended = _parse_dt(item.ends_at) if item.ends_at else datetime.utcnow()
    handled = len(open_alerts)
    for a in open_alerts:
        a.status = "resolved"
        a.ends_at = ended
        if a.incident_id:
            incidents.add(a.incident_id)
    # SessionLocal 关闭了 autoflush，统计 remaining 前先落盘
    db.flush()
    for iid in incidents:
        inc = db.get(Incident, iid)
        if not inc:
            continue
        summary = item.summary or ""
        db.add(Evidence(
            incident_id=inc.id,
            type="alert",
            content=f"告警恢复：{alertname} {summary}".strip(),
            source=source,
        ))
        remaining = db.query(Alert).filter(Alert.incident_id == inc.id, Alert.status == "firing").count()
        if remaining == 0 and inc.status != "resolved":
            inc.status = "resolved"
            inc.resolved_at = datetime.utcnow()
            db.add(Evidence(incident_id=inc.id, type="action", content="所有关联告警已恢复，自动收敛 Incident", source="incident_engine"))
            notify_events.append((inc.id, "resolved"))
    return handled, incidents, notify_events


def ingest_normalized_alerts(db: Session, source: str, items: list) -> dict:
    """统一告警入库：各监控平台 adapter 产出 NormalizedAlert 后走同一条链路
    （去重 / 静默 / 抑制 / 事件聚合 / RCA / Runbook / 通知 / 自动收敛）。"""
    created = 0
    deduped = 0
    resolved_alerts = 0
    silenced_alerts = 0
    suppressed_alerts = 0
    incidents: set[int] = set()
    new_incident_ids: set[int] = set()
    notify_events: list[tuple[int, str]] = []

    for item in items:
        labels = dict(item.labels or {})
        alertname = item.alertname or "unknown"
        instance = item.instance or ""
        fp = item.fingerprint or _fingerprint(labels, alertname, instance)
        status = (item.status or "firing").lower()

        if status == "resolved":
            handled, ids, n_events = _handle_resolved(db, item, alertname, fp, source)
            resolved_alerts += handled
            if not handled:
                deduped += 1
            incidents |= ids
            notify_events.extend(n_events)
            continue

        existing = db.query(Alert).filter(Alert.fingerprint == fp, Alert.status == "firing").first()
        if existing and existing.incident_id:
            inc = db.get(Incident, existing.incident_id)
            if inc and inc.status != "resolved":
                deduped += 1
                incidents.add(existing.incident_id)
                continue

        severity_v = (item.severity or "warning").lower()
        service_v = item.service or _pick(labels, ["service", "app", "job", "alertname"], "unknown")
        cluster_v = item.cluster or "default"
        namespace_v = item.namespace or "default"
        silence = match_silence(db, service_v, cluster_v, alertname, severity_v)
        inhibit = match_inhibit(db, service_v, cluster_v, alertname)

        starts_at = _parse_dt(item.starts_at)
        ends_at = _parse_dt(item.ends_at) if item.ends_at else None
        labels_json = json.dumps(labels, ensure_ascii=False)
        raw_json = json.dumps(item.raw or {}, ensure_ascii=False, default=str)
        summary = item.summary or ""
        description = item.description or ""

        if inhibit:
            # 被抑制的次生告警：照常入库、挂到源事件、不新建 Incident、不通知
            rule, src_alert = inhibit
            suppressed = Alert(
                fingerprint=fp,
                source=source,
                status="firing",
                severity=severity_v,
                alertname=alertname,
                service=service_v,
                cluster=cluster_v,
                namespace=namespace_v,
                instance=instance,
                summary=summary,
                description=description,
                starts_at=starts_at,
                ends_at=ends_at,
                labels_json=labels_json,
                raw_json=raw_json,
                incident_id=src_alert.incident_id,
                silenced=bool(silence),
                suppressed=True,
            )
            db.add(suppressed)
            db.flush()
            suppressed_alerts += 1
            if silence:
                silenced_alerts += 1
            if src_alert.incident_id:
                incidents.add(src_alert.incident_id)
                db.add(Evidence(
                    incident_id=src_alert.incident_id,
                    type="suppressed",
                    content=f"抑制规则 {rule.get('id')} 命中：{alertname} 被 {src_alert.alertname} 抑制（{rule.get('description', '')}）",
                    source="inhibit_rules",
                ))
            continue

        alert = Alert(
            fingerprint=fp,
            source=source,
            status="firing",
            severity=severity_v,
            alertname=alertname,
            service=service_v,
            cluster=cluster_v,
            namespace=namespace_v,
            instance=instance,
            summary=summary,
            description=description,
            starts_at=starts_at,
            ends_at=ends_at,
            labels_json=labels_json,
            raw_json=raw_json,
            silenced=bool(silence),
        )
        incident, is_new = _find_or_create_incident(db, alert)
        if is_new:
            new_incident_ids.add(incident.id)
        alert.incident_id = incident.id
        db.add(alert)
        db.flush()
        db.add(Evidence(
            incident_id=incident.id,
            type="alert",
            content=f"{alert.alertname} [{alert.severity}] {alert.summary or alert.description or alert.instance}".strip(),
            source=source,
        ))
        if silence:
            silenced_alerts += 1
            db.add(Evidence(
                incident_id=incident.id,
                type="silence",
                content=f"静默命中 #{silence.id}（{silence.reason or '无原因'}，至 {silence.ends_at.strftime('%Y-%m-%d %H:%M')} UTC）",
                source="silence",
            ))
        _refresh_incident(db, incident)
        incidents.add(incident.id)
        created += 1

    # attach matched runbooks
    for incident_id in incidents:
        incident = db.get(Incident, incident_id)
        if not incident:
            continue
        matched = match_runbooks(db, incident)
        for rb in matched:
            hint = f"\n\n[Runbook] {rb.name}\n{rb.steps_md}"
            if rb.name not in (incident.suggestion or ""):
                incident.suggestion = (incident.suggestion or "") + hint
                db.add(Evidence(incident_id=incident.id, type="runbook", content=f"匹配到 Runbook：{rb.name}", source="runbook_matcher"))

    for iid in new_incident_ids:
        notify_events.append((iid, "firing"))

    db.commit()

    resolved_ids = {iid for iid, ev in notify_events if ev == "resolved"}
    if resolved_ids:
        from app.services import postmortem_service
        for iid in resolved_ids:
            inc = db.get(Incident, iid)
            if not inc:
                continue
            try:
                postmortem_service.on_incident_resolved(db, inc)
            except Exception as e:  # 复盘沉淀失败不影响主流程
                print(f"[postmortem] skipped: {e}")

    notified = _dispatch_notifications(db, notify_events)
    return {
        "created_alerts": created,
        "deduped_alerts": deduped,
        "resolved_alerts": resolved_alerts,
        "silenced_alerts": silenced_alerts,
        "suppressed_alerts": suppressed_alerts,
        "incident_ids": sorted(incidents),
        "new_incidents": sorted(new_incident_ids),
        "notified": notified,
    }


def ingest_alertmanager(db: Session, payload: AlertmanagerWebhook) -> dict:
    """Alertmanager 兼容入口（含资产告警桥接）：转换为统一模型后走统一入库链路。"""
    from app.integrations.adapters.alertmanager import parse_model
    return ingest_normalized_alerts(db, "alertmanager", parse_model(payload))


def _dispatch_notifications(db: Session, events: list[tuple[int, str]]) -> list[dict]:
    """提交事务后发送通知，结果写回 Evidence 并记审计。"""
    results: list[dict] = []
    if not events:
        return results
    from app.services import notify_channels
    if not (notifier.is_available() or notify_channels.has_channels(db)):
        return results
    from app.core.security import audit

    for incident_id, event in events:
        inc = db.get(Incident, incident_id)
        if not inc:
            continue
        if getattr(inc, "silenced", False):
            audit("notify.skipped", str(inc.id), detail=f"{event} silenced")
            results.append({"incident_id": inc.id, "event": event, "sent": False, "reason": "silenced"})
            continue
        res = notifier.notify_incident(incident_to_dict(inc), event=event, db=db)
        if res.get("sent"):
            content = f"已推送通知（{res.get('provider')}）：{event}"
            db.add(Evidence(incident_id=inc.id, type="notify", content=content, source="notifier"))
            db.commit()
            audit("notify.sent", str(inc.id), detail=content)
        else:
            audit("notify.skipped", str(inc.id), detail=str(res.get("reason", "")))
        results.append({"incident_id": inc.id, "event": event, **res})
    return results


def resolve_incident_manually(db: Session, incident: Incident, actor: str = settings.operator_name) -> dict:
    incident.status = "resolved"
    incident.resolved_at = datetime.utcnow()
    db.add(Evidence(incident_id=incident.id, type="action", content="Incident resolved", source=actor))
    db.commit()
    from app.services import postmortem_service
    try:
        postmortem_service.on_incident_resolved(db, incident)
    except Exception as e:  # 复盘沉淀失败不影响解决流程
        print(f"[postmortem] skipped: {e}")
    return _dispatch_notifications(db, [(incident.id, "resolved")])
