"""集成配套路由：Zabbix 拉模式手动触发 / 集成状态。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.security import audit, require_token, require_role
from app.services import zabbix_service

router = APIRouter()


@router.get("/integrations/status")
def integrations_status():
    return {
        "zabbix": {
            "configured": zabbix_service.is_configured(),
            "poll_interval": settings.zabbix_poll_interval,
        },
        "remediation_executor": {
            "configured": bool(settings.remediation_executor_url),
            "signed": bool(settings.remediation_signing_secret),
        },
    }


@router.post("/integrations/zabbix/poll", dependencies=[Depends(require_role("operator"))])
def zabbix_poll_now(db: Session = Depends(get_db)):
    if not zabbix_service.is_configured():
        raise HTTPException(status_code=400, detail="Zabbix API not configured (ZABBIX_API_URL + ZABBIX_API_TOKEN or USER/PASSWORD)")
    try:
        res = zabbix_service.poll_once(db)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Zabbix poll failed: {e}")
    audit("zabbix.poll", detail=f"polled={res.get('polled')} created={res.get('created_alerts')} resolved={res.get('resolved_alerts')}")
    return res
