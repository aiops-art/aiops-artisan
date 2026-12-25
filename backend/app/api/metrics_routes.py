"""Prometheus 指标端点：GET /metrics（挂在根路径，不在 /api 下）。"""
from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.services import metrics_service

router = APIRouter()


@router.get("/metrics")
def metrics(db: Session = Depends(get_db)):
    return Response(content=metrics_service.render(db), media_type="text/plain; version=0.0.4; charset=utf-8")
