"""Prometheus 指标端点与自身健康探针：GET /metrics、/health/live、/health/ready。"""
from fastapi import APIRouter, Depends, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.db import engine, get_db
from app.core.config import settings
from app.services import metrics_service

router = APIRouter()


@router.get("/metrics")
def metrics(db: Session = Depends(get_db)):
    return Response(content=metrics_service.render(db), media_type="text/plain; version=0.0.4; charset=utf-8")


@router.get("/health/live")
def health_live():
    return {"status": "alive", "app": settings.app_name}


@router.get("/health/ready")
def health_ready(db: Session = Depends(get_db)):
    checks = {}
    try:
        db.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as e:
        checks["db"] = f"error: {type(e).__name__}"
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["engine"] = "ok"
    except Exception as e:
        checks["engine"] = f"error: {type(e).__name__}"
    ok = all(v == "ok" for v in checks.values())
    return Response(
        content=__import__("json").dumps({"status": "ready" if ok else "degraded", "checks": checks}),
        status_code=200 if ok else 503,
        media_type="application/json",
    )
