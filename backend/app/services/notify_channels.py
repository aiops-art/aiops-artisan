"""通知渠道路由：按 event / severity / cluster / service 匹配启用的渠道。"""
from sqlalchemy.orm import Session

from app.models.models import NotificationChannel

SEVERITY_RANK = {"critical": 3, "error": 3, "warning": 2, "info": 1, "unknown": 0}


def _split(v: str | None) -> list[str]:
    items = [x.strip() for x in (v or "").split(",") if x.strip()]
    if not items or items == ["*"]:
        return []
    return items


def has_channels(db: Session) -> bool:
    return db.query(NotificationChannel.id).first() is not None


def match_channels(db: Session, *, severity: str | None = None, cluster: str | None = None,
                   service: str | None = None, event: str = "firing") -> list[NotificationChannel]:
    rows = db.query(NotificationChannel).filter(NotificationChannel.enabled.is_(True)).all()
    out: list[NotificationChannel] = []
    sev_rank = SEVERITY_RANK.get((severity or "warning").lower(), 2)
    for ch in rows:
        events = _split(ch.events)
        if events and event not in events:
            continue
        if severity is not None and sev_rank < SEVERITY_RANK.get((ch.min_severity or "info").lower(), 1):
            continue
        clusters = _split(ch.clusters)
        if clusters and cluster and cluster not in clusters:
            continue
        services = _split(ch.services)
        if services and service and service not in services:
            continue
        out.append(ch)
    return out
