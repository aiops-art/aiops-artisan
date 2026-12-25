"""告警相似聚合与反馈加权降噪：基于标签 Jaccard + 时间衰减 clustering，辅助识别重复/连带噪声。"""
import json
from datetime import datetime, timedelta
from itertools import combinations

from sqlalchemy.orm import Session

from app.models.models import Alert, IncidentFeedback


def _labels(a: Alert) -> set[str]:
    out: set[str] = set()
    raw = getattr(a, "labels_json", "") or "{}"
    try:
        d = json.loads(raw)
        if isinstance(d, dict):
            for k, v in d.items():
                if k in ("alertname", "severity", "instance"):
                    continue
                out.add(f"{k}={v}")
    except Exception:
        pass
    if a.service:
        out.add(f"service={a.service}")
    if a.cluster:
        out.add(f"cluster={a.cluster}")
    if a.namespace:
        out.add(f"namespace={a.namespace}")
    return out


def _time(v: datetime | None) -> datetime:
    if v is None:
        return datetime.utcnow()
    if v.tzinfo:
        return v.replace(tzinfo=None)
    return v


def similarity(a: Alert, b: Alert, window_minutes: int = 30) -> float:
    """返回 0~1 相似度：标签/维度 Jaccard + 同名同源加权 + 时间衰减。"""
    la, lb = _labels(a), _labels(b)
    jaccard = len(la & lb) / len(la | lb) if (la | lb) else 0.0
    score = 0.65 * jaccard
    if (a.alertname or "").lower() == (b.alertname or "").lower():
        score += 0.25
    elif (a.alertname or "").split(":")[0].lower() == (b.alertname or "").split(":")[0].lower():
        score += 0.10
    delta = abs((_time(a.starts_at) - _time(b.starts_at)).total_seconds())
    if delta <= window_minutes * 60:
        score += 0.10 * (1 - delta / max(1, window_minutes * 60))
    return round(min(score, 1.0), 3)


def cluster_alerts(db: Session, window_minutes: int = 30, threshold: float = 0.55,
                   days: int = 7, limit: int = 300) -> dict:
    """近 days 天告警按相似度做单链接聚类，返回可合并降噪的簇。"""
    since = datetime.utcnow() - timedelta(days=days)
    alerts = (db.query(Alert).filter(Alert.created_at >= since)
              .order_by(Alert.created_at.desc()).limit(limit).all())
    n = len(alerts)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, j in combinations(range(n), 2):
        if abs((_time(alerts[i].starts_at) - _time(alerts[j].starts_at)).total_seconds()) > window_minutes * 60:
            continue
        if similarity(alerts[i], alerts[j], window_minutes) >= threshold:
            ri, rj = find(i), find(j)
            if ri != rj:
                parent[rj] = ri

    groups: dict[int, list[Alert]] = {}
    for i, a in enumerate(alerts):
        groups.setdefault(find(i), []).append(a)

    clusters = []
    for members in groups.values():
        if len(members) < 2:
            continue
        names = sorted({m.alertname or "unknown" for m in members})
        services = sorted({m.service or "unknown" for m in members})
        avg = sum(
            similarity(members[0], m, window_minutes) for m in members[1:]
        ) / (len(members) - 1)
        clusters.append({
            "size": len(members),
            "avg_similarity": round(avg, 3),
            "alertnames": names,
            "services": services,
            "sample": [{"id": m.id, "alertname": m.alertname, "service": m.service} for m in members[:5]],
        })
    clusters.sort(key=lambda c: (-c["size"], -c["avg_similarity"]))
    saved = sum(c["size"] - 1 for c in clusters)
    return {
        "window_minutes": window_minutes,
        "threshold": threshold,
        "alerts_scanned": n,
        "cluster_count": len(clusters),
        "mergeable_alerts": saved,
        "potential_reduction_pct": round(saved * 100 / max(1, n), 1),
        "clusters": clusters[:20],
    }


def feedback_weights(db: Session, days: int = 30) -> dict:
    """按服务统计误报率，用于降噪建议与规则置信度参考。"""
    from app.models.models import Incident

    since = datetime.utcnow() - timedelta(days=days)
    fbs = db.query(IncidentFeedback).filter(IncidentFeedback.created_at >= since).all()
    inc_ids = {f.incident_id for f in fbs}
    incs = {i.id: i.service or "unknown" for i in db.query(Incident).filter(Incident.id.in_(inc_ids)).all()} if inc_ids else {}
    buckets: dict[str, dict] = {}
    for f in fbs:
        b = buckets.setdefault(incs.get(f.incident_id, "unknown"), {"fp": 0, "tp": 0})
        if f.verdict == "false_positive":
            b["fp"] += 1
        elif f.verdict == "true_positive":
            b["tp"] += 1
    fp = sum(b["fp"] for b in buckets.values())
    tp = sum(b["tp"] for b in buckets.values())
    return {
        "window_days": days,
        "total_feedback": len(fbs),
        "false_positive": fp,
        "true_positive": tp,
        "false_positive_rate": round(fp * 100 / max(1, fp + tp), 1) if (fp + tp) else 0.0,
        "by_service": {k: {**v, "fp_rate": round(v["fp"] * 100 / max(1, v["fp"] + v["tp"]), 1)}
                       for k, v in sorted(buckets.items(), key=lambda kv: -kv[1]["fp"])},
    }
