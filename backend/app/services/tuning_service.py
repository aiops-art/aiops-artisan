"""误报反馈回流：按反馈聚合生成调优建议（静默草稿 / 阈值建议），支持一键采纳。"""
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models.models import Alert, Incident, IncidentFeedback, Silence


def suggestions(db: Session, days: int = 30) -> dict:
    days = max(1, min(days, 180))
    cutoff = datetime.utcnow() - timedelta(days=days)
    fbs = db.query(IncidentFeedback).filter(IncidentFeedback.created_at >= cutoff).all()
    fp = [f for f in fbs if f.verdict == "false_positive"]
    tp = [f for f in fbs if f.verdict == "true_positive"]

    inc_ids = {f.incident_id for f in fp}
    incs = {i.id: i for i in db.query(Incident).filter(Incident.id.in_(inc_ids)).all()} if inc_ids else {}
    groups: dict[tuple[str, str], dict] = {}
    for f in fp:
        inc = incs.get(f.incident_id)
        if not inc:
            continue
        alert = db.query(Alert).filter(Alert.incident_id == inc.id).order_by(Alert.starts_at.desc()).first()
        alertname = alert.alertname if alert else (inc.title.split(" / ")[-1] if " / " in (inc.title or "") else inc.title)
        key = (inc.service or "unknown", alertname or "*")
        g = groups.setdefault(key, {"service": key[0], "alertname": key[1], "count": 0, "reasons": {}})
        g["count"] += 1
        r = f.reason or "unspecified"
        g["reasons"][r] = g["reasons"].get(r, 0) + 1

    out: list[dict] = []
    for (svc, alertname), g in sorted(groups.items(), key=lambda kv: -kv[1]["count"]):
        top_reason = max(g["reasons"].items(), key=lambda kv: kv[1])[0]
        if g["count"] >= 2:
            out.append({
                "type": "silence_draft",
                "key": f"silence:{svc}:{alertname}",
                "title": f"为 {svc} / {alertname} 创建静默草稿",
                "message": f"近 {days} 天该告警被判误报 {g['count']} 次（主因：{top_reason}），建议创建静默或调整阈值；采纳后生效 24h。",
                "evidence": {"false_positive": g["count"], "reasons": g["reasons"]},
                "payload": {
                    "kind": "silence", "service": svc, "cluster": "*", "alertname": alertname,
                    "severity": "*", "duration_minutes": 1440,
                    "reason": f"误报反馈聚合自动建议（{g['count']} 次）",
                },
            })
        elif any(r in ("noise", "duplicate") for r in g["reasons"]):
            out.append({
                "type": "threshold_advice",
                "key": f"advice:{svc}:{alertname}",
                "title": f"复核 {svc} / {alertname} 的阈值或聚合配置",
                "message": f"近 {days} 天有 {g['count']} 次误报（原因：{', '.join(f'{k}×{v}' for k, v in g['reasons'].items())}）。建议检查阈值 / 重复告警聚合窗口。",
                "evidence": {"false_positive": g["count"], "reasons": g["reasons"]},
                "payload": None,
            })
    total = len(fp) + len(tp)
    fp_rate = round(len(fp) * 100 / max(1, total), 1) if total else 0
    from app.services import feedback_tuning
    penalty = feedback_tuning.penalty_for(feedback_tuning.feedback_stats(db, days=days))
    if penalty and not any(x["type"] == "confidence_adjustment" for x in out):
        out.append({
            "type": "confidence_adjustment",
            "key": "feedback:confidence_penalty",
            "title": f"误报反馈已回流：RCA 置信度自动下调 {penalty} 分",
            "message": f"近 {days} 天全局误报率 {fp_rate}%（{len(fp)} 误报 / {len(tp)} 有效），新事件 RCA 置信度将按服务/根因误报率下调（最多 25 分）。",
            "evidence": {"false_positive_rate": fp_rate, "penalty": penalty},
            "payload": None,
        })
    return {
        "window_days": days,
        "totals": {"false_positive": len(fp), "true_positive": len(tp), "false_positive_rate": fp_rate},
        "confidence_penalty": penalty,
        "suggestions": out,
    }


def apply_silence(db: Session, payload: dict, created_by: str) -> Silence:
    now = datetime.utcnow()
    minutes = max(1, min(int(payload.get("duration_minutes") or 1440), 10080))
    sl = Silence(
        kind=payload.get("kind") or "silence",
        service=payload.get("service") or "*",
        cluster=payload.get("cluster") or "*",
        alertname=payload.get("alertname") or "*",
        severity=payload.get("severity") or "*",
        reason=(payload.get("reason") or "采纳调优建议")[:255],
        created_by=created_by,
        starts_at=now, ends_at=now + timedelta(minutes=minutes),
    )
    db.add(sl)
    db.commit()
    db.refresh(sl)
    return sl
