"""数据保留与清理：只清理可再生成的日志/报告/快照类表，不碰事件与告警。"""
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import (AIReport, AuditLog, ChangeEvent, ChangeWindow, ImActionUse, InspectionRun,
                               OnCallShift, OpsRun, SecuritySnapshot)


def _targets():
    return [
        ("audit_logs", AuditLog, AuditLog.created_at),
        ("changes", ChangeEvent, ChangeEvent.occurred_at),
        ("ai_reports", AIReport, AIReport.created_at),
        ("security_snapshots", SecuritySnapshot, SecuritySnapshot.created_at),
        ("ops_runs", OpsRun, OpsRun.created_at),
        ("inspection_runs", InspectionRun, InspectionRun.created_at),
        ("change_windows", ChangeWindow, ChangeWindow.end_at),
        ("oncall_shifts", OnCallShift, OnCallShift.end_at),
        ("im_action_uses", ImActionUse, ImActionUse.used_at),
    ]


def _resolve_days(days: int) -> int:
    return max(1, min(days or settings.retention_days, 3650))


def preview(db: Session, days: int = 0) -> dict:
    d = _resolve_days(days)
    cutoff = datetime.utcnow() - timedelta(days=d)
    counts = {name: db.query(model).filter(col < cutoff).count() for name, model, col in _targets()}
    return {"days": d, "cutoff": cutoff.isoformat(), "counts": counts, "total": sum(counts.values())}


def prune(db: Session, days: int = 0, dry_run: bool = False) -> dict:
    res = preview(db, days)
    if dry_run:
        return {"dry_run": True, **res, "deleted": {}}
    cutoff = datetime.utcnow() - timedelta(days=res["days"])
    deleted = {}
    is_pg = db.bind.dialect.name == "postgresql"
    for name, model, col in _targets():
        try:
            if is_pg and name == "audit_logs":
                # 审计表为 append-only：仅允许带显式开关的保留清理（触发器校验 GUC）
                db.execute(text("SET LOCAL aiops.retention_prune = 'on'"))
            n = db.query(model).filter(col < cutoff).delete(synchronize_session=False)
            deleted[name] = n
        finally:
            if is_pg and name == "audit_logs":
                db.execute(text("SET LOCAL aiops.retention_prune = 'off'"))
    db.commit()
    return {"dry_run": False, **{k: res[k] for k in ("days", "cutoff")}, "deleted": deleted,
            "total_deleted": sum(deleted.values())}
