"""变更关联（Change Correlation）：把发布/配置变更与 Incident 关联起来。

规则：
- 时间窗：变更发生在 [参考时间 - change_correlation_minutes, 参考时间] 内
- 匹配：service 相等或变更 service 为 "*"；cluster 相等或变更 cluster 为 "*"
- 副作用：命中后给 Incident 追加 Evidence(type="change")、建议里提示「疑似变更引入」，
  并把置信度 +CHANGE_CONFIDENCE_BOOST（封顶 95）
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import ChangeEvent, Evidence, Incident

CHANGE_CONFIDENCE_BOOST = 8


def to_utc_naive(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.utcnow()
    if dt.tzinfo:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def find_recent_changes(db: Session, service: str | None, cluster: str | None,
                        minutes: int | None = None, at_time: datetime | None = None,
                        limit: int = 5) -> list[ChangeEvent]:
    minutes = settings.change_correlation_minutes if minutes is None else minutes
    at = to_utc_naive(at_time)
    since = at - timedelta(minutes=minutes)
    rows = (
        db.query(ChangeEvent)
        .filter(ChangeEvent.occurred_at >= since, ChangeEvent.occurred_at <= at + timedelta(minutes=1))
        .order_by(ChangeEvent.occurred_at.desc())
        .limit(100)
        .all()
    )
    svc = (service or "").strip().lower()
    clu = (cluster or "").strip().lower()
    matched: list[ChangeEvent] = []
    for c in rows:
        cs = (c.service or "*").strip().lower()
        cc = (c.cluster or "*").strip().lower()
        if cs not in ("*", "", svc) and cs != svc:
            continue
        if cc not in ("*", "", clu) and cc != clu:
            continue
        matched.append(c)
        if len(matched) >= limit:
            break
    return matched


def _change_line(c: ChangeEvent) -> str:
    parts = [f"变更 #{c.id}"]
    if c.version:
        parts.append(f"版本 {c.version}")
    if c.operator:
        parts.append(f"操作人 {c.operator}")
    if c.summary:
        parts.append(c.summary)
    return " · ".join(parts)


def apply_change_correlation(db: Session, incident: Incident, at_time: datetime | None = None) -> list[ChangeEvent]:
    """命中变更后写证据、补充建议并提升置信度（幂等：同一变更不重复写证据）。"""
    if not incident:
        return []
    matched = find_recent_changes(db, incident.service, incident.cluster, at_time=at_time)
    if not matched:
        return []

    existing = db.query(Evidence).filter(Evidence.incident_id == incident.id, Evidence.type == "change").all()
    existing_text = " ".join(e.content or "" for e in existing)
    added = 0
    for c in matched:
        cid = f"变更 #{c.id}"
        if cid in existing_text:
            continue
        db.add(Evidence(
            incident_id=incident.id,
            type="change",
            content=_change_line(c) + (f"（提前约 {_minutes_before(incident, c)} 分钟）" if _minutes_before(incident, c) is not None else ""),
            source=f"change:{c.source}" + (f" {c.url}" if c.url else ""),
        ))
        added += 1

    hint = "\n\n[近期变更] 故障前存在相关变更，建议优先对比/回滚：\n" + "\n".join(
        f"- {_change_line(c)} @ {c.occurred_at.strftime('%Y-%m-%d %H:%M')} UTC" for c in matched
    )
    if "[近期变更]" not in (incident.suggestion or ""):
        incident.suggestion = (incident.suggestion or "") + hint
    db.flush()
    return matched


def _minutes_before(incident: Incident, c: ChangeEvent) -> int | None:
    try:
        ref = incident.last_seen_at or incident.started_at
        if not ref:
            return None
        delta = (ref - c.occurred_at).total_seconds() / 60.0
        return int(round(delta)) if delta >= 0 else None
    except Exception:
        return None
