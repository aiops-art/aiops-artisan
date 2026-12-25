"""定时巡检任务：复用只读运维指令模板（disk_usage/check_disk_inode/k8s_pods...），异常自动生成事件。"""
import re
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.security import audit
from app.integrations.base import NormalizedAlert
from app.models.models import InspectionPlan, InspectionRun, Incident
from app.services import incident_engine, ops_service

DEFAULT_THRESHOLD = 90.0


def plan_to_dict(p: InspectionPlan) -> dict:
    return {"id": p.id, "name": p.name, "template_id": p.template_id, "target": p.target, "params": p.params or {},
            "interval_minutes": p.interval_minutes, "enabled": p.enabled,
            "last_run_at": p.last_run_at.isoformat() if p.last_run_at else None,
            "created_at": p.created_at.isoformat() if p.created_at else None}


def run_to_dict(r: InspectionRun) -> dict:
    return {"id": r.id, "plan_id": r.plan_id, "plan_name": r.plan_name, "template_id": r.template_id,
            "target": r.target, "ops_run_id": r.ops_run_id, "status": r.status, "summary": r.summary,
            "output": r.output or "", "incident_id": r.incident_id,
            "created_at": r.created_at.isoformat() if r.created_at else None}


def run_plan(db: Session, plan: InspectionPlan, now: datetime | None = None) -> InspectionRun:
    now = now or datetime.utcnow()
    params = dict(plan.params or {})
    threshold = float(params.pop("threshold", DEFAULT_THRESHOLD))
    run = ops_service.create_run(db, plan.template_id, plan.target, params, requested_by="巡检任务")
    output = run.output or ""
    anomaly = False
    summary = ""
    incident_id = None
    if run.status != "succeeded":
        anomaly = True
        summary = f"巡检执行失败（rc={run.exit_code}）：{(output.splitlines()[0] if output else '')[:160]}"
    else:
        pcts = [int(x) for x in re.findall(r"(\d+)%", output)]
        over = [p for p in pcts if p >= threshold]
        if over:
            anomaly = True
            summary = f"发现 {len(over)} 项指标 ≥{threshold:.0f}%（最高 {max(over)}%）"
        else:
            summary = f"正常（最大 {max(pcts) if pcts else 0}% < {threshold:.0f}%）"
    _na_kw = dict(
        alertname=f"巡检异常 · {plan.name}", severity="warning",
        service=plan.target, cluster="inspection", namespace="inspection",
        instance=plan.target, summary=summary,
        description=f"巡检任务 {plan.name}（{plan.template_id}）在 {plan.target} 发现异常",
        fingerprint=f"inspection-{plan.id}-{plan.template_id}-{plan.target}",
    )
    if anomaly:
        alert = NormalizedAlert(status="firing", **_na_kw)
        incident_engine.ingest_normalized_alerts(db, "inspection", [alert])
        inc = (db.query(Incident)
               .filter(Incident.cluster == "inspection", Incident.service == plan.target,
                       Incident.title.contains(plan.name), Incident.status != "resolved")
               .order_by(Incident.id.desc()).first())
        incident_id = inc.id if inc else None
    else:
        # 巡检恢复正常：发 resolved 告警让引擎自动收敛对应巡检事件（避免事件只开不关）
        try:
            incident_engine.ingest_normalized_alerts(db, "inspection", [NormalizedAlert(status="resolved", ends_at=now, **_na_kw)])
        except Exception:
            pass
    ir = InspectionRun(plan_id=plan.id, plan_name=plan.name, template_id=plan.template_id, target=plan.target,
                       ops_run_id=run.id, status=("anomaly" if anomaly else "ok"), summary=summary,
                       output=output[:4000], incident_id=incident_id, created_at=now)
    plan.last_run_at = now
    db.add(ir)
    db.commit()
    db.refresh(ir)
    audit("inspection.run", str(plan.id), detail=f"status={ir.status} incident_id={incident_id} summary={summary}"[:200])
    return ir


_RUN_DUE_LOCK = __import__("threading").Lock()


def run_due(db: Session, now: datetime | None = None) -> dict:
    if not _RUN_DUE_LOCK.acquire(blocking=False):
        return {"ran": [], "count": 0, "skipped": "busy"}
    try:
        return _run_due_unlocked(db, now)
    finally:
        _RUN_DUE_LOCK.release()


def _run_due_unlocked(db: Session, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    plans = db.query(InspectionPlan).filter(InspectionPlan.enabled == True).all()  # noqa: E712
    ran = []
    for p in plans:
        if p.last_run_at and now - p.last_run_at < timedelta(minutes=max(1, int(p.interval_minutes or 60))):
            continue
        try:
            ir = run_plan(db, p, now)
            ran.append({"plan_id": p.id, "status": ir.status, "incident_id": ir.incident_id})
        except Exception as e:  # 单个计划失败不影响其他
            ran.append({"plan_id": p.id, "status": "failed", "error": str(e)[:160]})
    return {"ran": ran, "count": len(ran)}
