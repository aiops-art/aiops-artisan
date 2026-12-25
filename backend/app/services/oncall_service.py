"""值班排班 + 未认领升级策略。"""
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.security import audit
from app.models.models import EscalationPolicy, Evidence, Incident, OnCallShift
from app.services import notifier


def current_shift(db: Session, at: datetime | None = None) -> OnCallShift | None:
    at = at or datetime.utcnow()
    return (db.query(OnCallShift)
            .filter(OnCallShift.start_at <= at, OnCallShift.end_at >= at)
            .order_by(OnCallShift.id.desc()).first())


def active_policy(db: Session) -> EscalationPolicy | None:
    return db.query(EscalationPolicy).filter(EscalationPolicy.enabled == True).order_by(EscalationPolicy.id.desc()).first()  # noqa: E712


def shift_to_dict(s: OnCallShift) -> dict:
    return {"id": s.id, "schedule_name": s.schedule_name, "user_name": s.user_name, "contact": s.contact,
            "start_at": s.start_at.isoformat() if s.start_at else None,
            "end_at": s.end_at.isoformat() if s.end_at else None,
            "created_at": s.created_at.isoformat() if s.created_at else None}


def policy_to_dict(p: EscalationPolicy) -> dict:
    return {"id": p.id, "name": p.name, "enabled": p.enabled, "steps": p.steps or [],
            "created_at": p.created_at.isoformat() if p.created_at else None}


_ESC_LOCK = __import__("threading").Lock()


def run_escalation(db: Session, now: datetime | None = None) -> dict:
    """兜底巡检：未分配事件自动挂当前值班人；超过升级步长逐级升级并通知（通知失败不推进级别）。"""
    if not _ESC_LOCK.acquire(blocking=False):
        return {"assigned": 0, "escalated": 0, "notify_failed": 0, "details": [], "skipped": "busy"}
    try:
        return _run_escalation_unlocked(db, now)
    finally:
        _ESC_LOCK.release()


def _run_escalation_unlocked(db: Session, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    result = {"assigned": 0, "escalated": 0, "notify_failed": 0, "details": []}
    sh = current_shift(db, now)
    pol = active_policy(db)
    steps = []
    if pol and isinstance(pol.steps, list):
        steps = sorted([st for st in pol.steps if isinstance(st, dict)], key=lambda x: int(x.get("after_minutes") or 0))
    pending_audits: list[tuple[str, str, str]] = []
    open_incs = db.query(Incident).filter(Incident.status.in_(("open", "ack"))).all()
    for inc in open_incs:
        changed = False
        if not inc.assignee and sh:
            inc.assignee = sh.user_name
            db.add(Evidence(incident_id=inc.id, type="action", source="oncall",
                            content=f"值班自动分配：{sh.user_name}（排班 {sh.schedule_name}）"))
            result["assigned"] += 1
            result["details"].append(f"#{inc.id} 分配给 {sh.user_name}")
            changed = True
        age_min = (now - inc.started_at).total_seconds() / 60 if inc.started_at else 0
        due_idx = [i for i, st in enumerate(steps) if age_min >= float(st.get("after_minutes") or 0)]
        if due_idx:
            idx = due_idx[-1]
            cur = int(inc.escalated_level or 0)
            if idx + 1 > cur:
                target = str(steps[idx].get("notify") or "").strip() or (sh.user_name if sh else "on-call")
                title = f"[AIOps Artisan] ⏰ 事件升级 L{idx + 1}：#{inc.id} {inc.title}"
                text = (f"事件 #{inc.id} {inc.title}（{inc.service}）未认领/未解决已 {int(age_min)} 分钟，"
                        f"升级至：{target}（策略 {pol.name if pol else '-'}，L{idx + 1}）")
                sent = notifier.notify_text(db, title, text, event="escalation", severity="critical", force=True)
                if not sent.get("sent"):
                    # 通知未发出：不推进 escalated_level，下一轮仍会重试该级别
                    result["notify_failed"] += 1
                    result["details"].append(f"#{inc.id} L{idx + 1} 通知未发出（{sent.get('reason') or 'no channel'}），保持原级待重试")
                    continue
                inc.escalated_level = idx + 1
                if target:
                    inc.assignee = target
                db.add(Evidence(incident_id=inc.id, type="action", source="oncall",
                                content=f"超时升级 L{idx + 1} → {target}（已等待 {int(age_min)} 分钟）"))
                pending_audits.append((str(inc.id), f"level={idx + 1} target={target} sent=True", "oncall.escalated"))
                result["escalated"] += 1
                result["details"].append(f"#{inc.id} 升级 L{idx + 1} → {target}")
                changed = True
        if changed:
            db.commit()  # 先提交再做 audit（audit 走独立会话，避免 SQLite 写锁）
    db.commit()
    for target_id, detail, action in pending_audits:
        audit(action, target_id, detail=detail)
    return result
