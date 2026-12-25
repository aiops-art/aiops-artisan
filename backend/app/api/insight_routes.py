"""历史趋势 / 安全态势 路由。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import require_token, audit, require_role
from app.models.models import Asset
from app.core.config import settings
from app.services import asset_service, maintenance_service, security_service, tuning_service

router = APIRouter()


@router.get("/trends/ops")
def trends_ops(days: int = 7, db: Session = Depends(get_db)):
    """运维趋势：按天聚合事件/告警/严重级别/MTTR/静默/抑制。"""
    return asset_service.trends_ops(db, days=days)


@router.get("/trends/metrics")
def trends_metrics(asset_id: str, metric: str, days: int = 7, db: Session = Depends(get_db)):
    """单资产单指标的历史序列（来自 cms_metrics 快照历史）。"""
    if not db.get(Asset, asset_id):
        raise HTTPException(status_code=404, detail="Asset not found")
    if not metric:
        raise HTTPException(status_code=400, detail="metric is required")
    return asset_service.trends_metric(db, asset_id, metric, days=days)


@router.post("/assets/seed-history", dependencies=[Depends(require_role("operator"))])
def seed_asset_history(days: int = 7, db: Session = Depends(get_db)):
    """为资产生成过去 N 天模拟指标历史（synthetic=True，仅用于演示趋势图）。"""
    res = asset_service.seed_metric_history(db, days=days)
    audit("assets.seed_history", detail=f"days={res.get('days')} inserted={res.get('inserted')}")
    return {"ok": True, **res}


@router.get("/security/posture")
def security_posture(days: int = 7, db: Session = Depends(get_db)):
    """安全态势：平台安全基线自检 + 安全类告警 + TLS 证书巡检（SECURITY_TLS_TARGETS 未配置时不联网）。"""
    return security_service.posture(db, days=days)


@router.get("/security/history")
def security_history(days: int = 30, db: Session = Depends(get_db)):
    """安全评分历史（posture 计算时落快照，1 小时内合并）。"""
    return security_service.history(db, days=days)


@router.get("/maintenance/retention")
def retention_preview(days: int = 0, db: Session = Depends(get_db)):
    """数据保留预览：返回超过保留期的各类记录数量（不删除）。"""
    return maintenance_service.preview(db, days=days)


@router.post("/maintenance/prune", dependencies=[Depends(require_role("admin"))])
def retention_prune(days: int = 0, dry_run: bool = True, db: Session = Depends(get_db)):
    """按保留天数清理 audit_logs / changes / ai_reports / security_snapshots。"""
    res = maintenance_service.prune(db, days=days, dry_run=dry_run)
    if not dry_run:
        audit("maintenance.prune", detail=f"days={res['days']} deleted={res.get('total_deleted')}")
    return res


class TuningApplyIn(BaseModel):
    kind: str = "silence"
    service: str = "*"
    cluster: str = "*"
    alertname: str = "*"
    severity: str = "*"
    duration_minutes: int = 1440
    reason: str = ""


@router.get("/analytics/feedback-tuning")
def feedback_tuning_stats(days: int = 30, service: str | None = None, db: Session = Depends(get_db)):
    """误报反馈对 RCA 置信度的回流权重与样本统计。"""
    from app.services import feedback_tuning
    stats = feedback_tuning.feedback_stats(db, service=service, days=days)
    return {**stats, "penalty": feedback_tuning.penalty_for(stats)}


@router.get("/analytics/tuning-suggestions")
def tuning_suggestions(days: int = 30, db: Session = Depends(get_db)):
    """误报反馈回流：按 (service, alertname) 聚合误报反馈，生成静默草稿/阈值建议。"""
    return tuning_service.suggestions(db, days=days)


@router.post("/analytics/tuning/apply", dependencies=[Depends(require_role("operator"))])
def tuning_apply(payload: TuningApplyIn, db: Session = Depends(get_db)):
    """一键采纳调优建议（创建静默）。"""
    sl = tuning_service.apply_silence(db, payload.model_dump(), created_by=settings.operator_name)
    audit("analytics.tuning_apply", str(sl.id), detail=f"{sl.service}/{sl.alertname} {sl.reason}"[:200])
    return {"ok": True, "silence_id": sl.id, "ends_at": sl.ends_at.isoformat()}
