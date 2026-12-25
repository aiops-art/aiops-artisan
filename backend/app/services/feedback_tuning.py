"""误报反馈回流：按服务/根因的近期误报率下调 RCA 置信度，形成「反馈→降噪」闭环。"""
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models.models import Incident, IncidentFeedback


def feedback_stats(db: Session, service: str | None = None, root_cause: str | None = None, days: int = 30) -> dict:
    days = max(1, min(int(days), 180))
    since = datetime.utcnow() - timedelta(days=days)
    q = (db.query(IncidentFeedback, Incident)
         .join(Incident, Incident.id == IncidentFeedback.incident_id)
         .filter(IncidentFeedback.created_at >= since))
    if service:
        q = q.filter(Incident.service == service)
    if root_cause:
        q = q.filter(Incident.root_cause == root_cause)
    rows = q.all()
    fp = sum(1 for f, _ in rows if f.verdict == "false_positive")
    tp = sum(1 for f, _ in rows if f.verdict == "true_positive")
    total = fp + tp
    rate = round(fp * 100 / total, 1) if total else 0.0
    return {"days": days, "false_positive": fp, "true_positive": tp,
            "total": total, "false_positive_rate": rate}


def penalty_for(stats: dict, min_samples: int = 2) -> int:
    """样本达阈值后，按误报率最多下调 25 分置信度。"""
    if stats["total"] < min_samples or stats["false_positive_rate"] < 30:
        return 0
    return min(25, int(round(stats["false_positive_rate"] * 0.3)))


def adjust_confidence(db: Session, service: str | None, root_cause: str | None,
                      base_confidence: int, days: int = 30) -> tuple[int, dict]:
    svc_stats = feedback_stats(db, service=service, days=days)
    rc_stats = feedback_stats(db, service=service, root_cause=root_cause, days=days) if root_cause else svc_stats
    penalty = max(penalty_for(rc_stats), penalty_for(svc_stats))
    adjusted = max(20, int(base_confidence) - penalty)
    return adjusted, {
        "base": int(base_confidence), "penalty": penalty, "adjusted": adjusted,
        "service_stats": svc_stats, "root_cause_stats": rc_stats,
        "note": (f"误报反馈回流：置信度 -{penalty}（近 {days} 天该服务误报率 "
                 f"{svc_stats['false_positive_rate']}%）") if penalty else "",
    }
