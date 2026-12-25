"""资产纳管 / 图谱 / 巡检 / 运维 AI 路由（云资产管理模块）。"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import require_token, audit, require_role
from app.models.models import AssetAlert
from app.schemas.schemas import AssetReportRequest, SelfHealRequest
from app.services import asset_service

router = APIRouter()


@router.post("/assets/scan/start", dependencies=[Depends(require_role("operator"))])
def start_asset_scan(db: Session = Depends(get_db)):
    """触发资产纳管扫描：刷新资产/指标，超阈值指标转告警并创建 Incident。"""
    res = asset_service.run_scan(db)
    audit("assets.scan", detail=str(res)[:300])
    return res


@router.post("/assets/seed", dependencies=[Depends(require_role("operator"))])
def seed_assets(db: Session = Depends(get_db)):
    res = asset_service.ensure_seeded(db)
    if res is None:
        return {"ok": True, "status": "skipped", "reason": "assets already exist"}
    audit("assets.seed", detail=str(res)[:300])
    return {"ok": True, **res}


@router.get("/assets/scan/status")
def asset_scan_status(db: Session = Depends(get_db)):
    return asset_service.scan_status(db)


@router.get("/assets/dashboard")
def asset_dashboard(db: Session = Depends(get_db)):
    return asset_service.dashboard(db)


@router.get("/assets/summary")
def asset_summary(db: Session = Depends(get_db)):
    return asset_service.assets_summary(db)


@router.get("/assets")
def list_assets(
    group: str | None = None,
    service: str | None = None,
    region: str | None = None,
    status: str | None = None,
    q: str | None = None,
    db: Session = Depends(get_db),
):
    return asset_service.list_assets(db, group=group, service=service, region=region, status=status, q=q)


@router.get("/assets/{asset_id}")
def get_asset(asset_id: str, db: Session = Depends(get_db)):
    item = asset_service.get_asset(db, asset_id)
    if not item:
        raise HTTPException(status_code=404, detail="Asset not found")
    return item


@router.get("/asset-graph")
def asset_graph(limit: int = 120, db: Session = Depends(get_db)):
    return asset_service.graph(db, limit=limit)


@router.get("/asset-alerts/summary")
def asset_alert_summary(db: Session = Depends(get_db)):
    return asset_service.alert_summary(db)


@router.get("/asset-alerts")
def asset_alerts(severity: str | None = None, active_only: bool = True, limit: int = 200,
                 db: Session = Depends(get_db)):
    return asset_service.list_asset_alerts(db, severity=severity, active_only=active_only, limit=limit)


@router.post("/asset-alerts/{alert_id}/resolve", dependencies=[Depends(require_role("operator"))])
def resolve_asset_alert(alert_id: int, db: Session = Depends(get_db)):
    al = db.get(AssetAlert, alert_id)
    if not al:
        raise HTTPException(status_code=404, detail="Asset alert not found")
    al.resolved_at = al.resolved_at or datetime.utcnow()
    db.commit()
    audit("asset_alert.resolve", str(alert_id), detail=al.asset_id)
    return {"ok": True, "id": alert_id}


@router.post("/ai/asset-report", dependencies=[Depends(require_role("operator"))])
def ai_asset_report(body: AssetReportRequest, db: Session = Depends(get_db)):
    res = asset_service.ai_asset_report(db, body.asset_ids, body.prompt)
    audit("ai.asset_report", detail=f"assets={res.get('asset_count')} fallback={res.get('fallback')}")
    return res


@router.post("/ai/self-heal", dependencies=[Depends(require_role("operator"))])
def ai_self_heal(body: SelfHealRequest, db: Session = Depends(get_db)):
    res = asset_service.self_heal_plan(db, body.asset_ids, body.issue, body.dry_run)
    audit("ai.self_heal", detail=f"actions={len(res.get('actions', []))} dry_run={body.dry_run}")
    return res
