"""静默 / 维护窗口 / 抑制规则 / 告警质量统计。"""
from datetime import datetime
from pathlib import Path

import yaml
from sqlalchemy.orm import Session

from app.models.models import Alert, Incident, IncidentFeedback, Silence

INHIBIT_FILE = Path(__file__).resolve().parents[1] / "rules" / "inhibit_rules.yaml"


def _as_utc_naive(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.utcnow()
    if dt.tzinfo:
        from datetime import timezone
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def active_silences(db: Session, now: datetime | None = None) -> list[Silence]:
    now = _as_utc_naive(now)
    return (
        db.query(Silence)
        .filter(Silence.starts_at <= now, Silence.ends_at > now)
        .order_by(Silence.ends_at.asc())
        .all()
    )


def _match(val: str | None, target: str | None) -> bool:
    v = (val or "*").strip().lower()
    t = (target or "").strip().lower()
    return v in ("*", "") or v == t


def match_silence(db: Session, service: str | None, cluster: str | None,
                  alertname: str | None, severity: str | None,
                  now: datetime | None = None) -> Silence | None:
    for s in active_silences(db, now):
        if (_match(s.service, service) and _match(s.cluster, cluster)
                and _match(s.alertname, alertname) and _match(s.severity, severity)):
            return s
    return None


def load_inhibit_rules() -> list[dict]:
    if not INHIBIT_FILE.exists():
        return []
    with INHIBIT_FILE.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data.get("inhibit_rules", []) or []


def match_inhibit(db: Session, service: str | None, cluster: str | None,
                  alertname: str | None) -> tuple[dict, Alert] | None:
    """若入站告警被已有告警抑制，返回 (rule, source_alert)。"""
    rules = load_inhibit_rules()
    if not rules or not alertname:
        return None
    name = alertname.strip().lower()
    open_alerts = db.query(Alert).filter(Alert.status == "firing", Alert.suppressed == False).all()  # noqa: E712
    for rule in rules:
        targets = [t.strip().lower() for t in ((rule.get("targets") or {}).get("alertnames") or [])]
        if name not in targets:
            continue
        src = rule.get("source") or {}
        src_name = (src.get("alertname") or "").strip().lower()
        for a in open_alerts:
            if (a.alertname or "").strip().lower() != src_name:
                continue
            if src.get("same_cluster") and (a.cluster or "") != (cluster or ""):
                continue
            if src.get("same_service") and (a.service or "") != (service or ""):
                continue
            return rule, a
    return None


def noise_analytics(db: Session, days: int = 7) -> dict:
    from datetime import timedelta
    from sqlalchemy import func

    since = datetime.utcnow() - timedelta(days=days)
    alerts = db.query(Alert).filter(Alert.created_at >= since).all()
    by_name: dict[str, dict] = {}
    by_service: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    silenced = suppressed = 0
    for a in alerts:
        item = by_name.setdefault(a.alertname or "unknown", {"alertname": a.alertname or "unknown", "total": 0, "silenced": 0, "suppressed": 0})
        item["total"] += 1
        if getattr(a, "silenced", False):
            item["silenced"] += 1
            silenced += 1
        if getattr(a, "suppressed", False):
            item["suppressed"] += 1
            suppressed += 1
        by_service[a.service or "unknown"] = by_service.get(a.service or "unknown", 0) + 1
        by_severity[a.severity or "unknown"] = by_severity.get(a.severity or "unknown", 0) + 1

    top_alertnames = sorted(by_name.values(), key=lambda x: (-x["total"], x["alertname"]))[:10]
    top_services = sorted(({"service": k, "total": v} for k, v in by_service.items()), key=lambda x: -x["total"])[:10]
    rule_hits = [{"root_cause": rc, "total": n} for rc, n in db.query(Incident.root_cause, func.count(Incident.id)).group_by(Incident.root_cause).order_by(func.count(Incident.id).desc()).limit(10).all()]

    fbs = db.query(IncidentFeedback).filter(IncidentFeedback.created_at >= since).all()
    tp = sum(1 for f in fbs if f.verdict == "true_positive")
    fp = sum(1 for f in fbs if f.verdict == "false_positive")
    reasons: dict[str, int] = {}
    for f in fbs:
        if f.verdict == "false_positive":
            r = f.reason or "other"
            reasons[r] = reasons.get(r, 0) + 1

    return {
        "window_days": days,
        "alerts_total": len(alerts),
        "silenced_alerts": silenced,
        "suppressed_alerts": suppressed,
        "active_silences": len(active_silences(db)),
        "top_alertnames": top_alertnames,
        "top_services": top_services,
        "by_severity": by_severity,
        "rule_hits": rule_hits,
        "feedback": {
            "total": len(fbs),
            "true_positive": tp,
            "false_positive": fp,
            "false_positive_rate": round(fp / len(fbs) * 100, 1) if fbs else 0.0,
            "false_positive_reasons": sorted(({"reason": k, "total": v} for k, v in reasons.items()), key=lambda x: -x["total"]),
        },
    }
