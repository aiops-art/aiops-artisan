"""多监控源入站 Webhook：POST /api/webhooks/{source}

支持的 source：alertmanager | zabbix | grafana | aliyun | generic
鉴权：AUTH_ENABLED 时走 X-API-Token；WEBHOOK_SECRET 设置后必须带 X-Webhook-Token。
"""
import hashlib
import hmac
import json
import threading
import time
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.security import audit, webhook_auth
from app.integrations.adapters import ADAPTERS
from app.models.models import InboundWebhookLog
from app.services.incident_engine import ingest_normalized_alerts

router = APIRouter()

_MAX_RAW = 4000
_sign_seen: dict[str, int] = {}
_sign_lock = threading.Lock()


def sign_webhook_body(secret: str, timestamp: str, raw: bytes) -> str:
    """入站签名算法：hex(HMAC_SHA256(secret, f"{timestamp}." + raw_body))。"""
    return hmac.new(secret.encode("utf-8"), timestamp.encode("utf-8") + b"." + raw, hashlib.sha256).hexdigest()


def _prune_seen(now: int) -> None:
    cutoff = now - max(30, int(settings.webhook_timestamp_tolerance)) * 2
    for k, v in list(_sign_seen.items()):
        if v < cutoff:
            _sign_seen.pop(k, None)


async def verify_webhook_signature(request: Request, x_timestamp: str | None = Header(default=None),
                                   x_signature: str | None = Header(default=None)) -> None:
    """WEBHOOK_SIGNING_SECRET 配置后启用：校验 X-Timestamp 时间窗 + HMAC 签名 + 签名防重放。"""
    secret = settings.webhook_signing_secret
    if not secret:
        return
    raw = await request.body()
    if not x_timestamp or not x_signature:
        raise HTTPException(status_code=401, detail="Missing X-Timestamp / X-Signature")
    try:
        ts = int(x_timestamp)
    except ValueError:
        raise HTTPException(status_code=401, detail="X-Timestamp must be unix seconds")
    now = int(time.time())
    tol = max(30, int(settings.webhook_timestamp_tolerance))
    if abs(now - ts) > tol:
        raise HTTPException(status_code=401, detail=f"Timestamp outside tolerance (±{tol}s)")
    sig = x_signature.split("=", 1)[-1].strip().lower()
    expect = sign_webhook_body(secret, x_timestamp, raw)
    if not hmac.compare_digest(expect, sig):
        raise HTTPException(status_code=401, detail="Invalid signature")
    with _sign_lock:
        _prune_seen(now)
        if sig in _sign_seen:
            raise HTTPException(status_code=409, detail="Replay detected (duplicate signature)")
        _sign_seen[sig] = ts


def record_inbound(db: Session, source: str, status: str, result: str, payload) -> None:
    """记录入站 Webhook 日志（失败不阻断主流程）。"""
    try:
        db.add(InboundWebhookLog(
            source=(source or "unknown")[:32], status=status, result=(result or "")[:255],
            raw_json=json.dumps(payload, ensure_ascii=False, default=str)[:_MAX_RAW] if payload is not None else "",
        ))
        db.commit()
    except Exception:
        db.rollback()


@router.get("/webhooks/inbound")
def inbound_stats(days: int = 7, db: Session = Depends(get_db)):
    """各监控源最近接收情况：今日/累计/错误数/最近一次时间与结果。"""
    days = max(1, min(days, 90))
    since = datetime.utcnow() - timedelta(days=days)
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = db.query(InboundWebhookLog).filter(InboundWebhookLog.created_at >= since).all()
    agg = {k: {"source": k, "total": 0, "today": 0, "errors": 0, "last_at": None, "last_status": None, "last_result": ""}
           for k in ADAPTERS}
    for r in rows:
        a = agg.setdefault(r.source, {"source": r.source, "total": 0, "today": 0, "errors": 0,
                                      "last_at": None, "last_status": None, "last_result": ""})
        a["total"] += 1
        if r.created_at >= today:
            a["today"] += 1
        if r.status != "ok":
            a["errors"] += 1
        if a["last_at"] is None or r.created_at > a["last_at"]:
            a["last_at"] = r.created_at
            a["last_status"] = r.status
            a["last_result"] = r.result
    sources = []
    for src in sorted(agg):
        a = agg[src]
        if a["last_at"] is not None:
            a["last_at"] = a["last_at"].isoformat()
        sources.append(a)
    return {"window_days": days, "secret_configured": bool(settings.webhook_secret), "sources": sources}


@router.post("/webhooks/{source}", dependencies=[Depends(webhook_auth), Depends(verify_webhook_signature)])
def inbound_webhook(source: str, payload: dict, x_webhook_token: str | None = Header(default=None),
                    db: Session = Depends(get_db)):
    key = (source or "").lower()
    if not settings.webhook_signing_secret and settings.webhook_secret and x_webhook_token != settings.webhook_secret:
        record_inbound(db, key, "rejected", "invalid webhook token", payload)
        raise HTTPException(status_code=401, detail="Invalid or missing X-Webhook-Token")
    parser = ADAPTERS.get(key)
    if not parser:
        record_inbound(db, key, "rejected", "unknown source", payload)
        raise HTTPException(status_code=404, detail=f"Unknown source '{source}'. Supported: {', '.join(sorted(ADAPTERS))}")
    try:
        items = parser(payload)
    except ValueError as e:
        record_inbound(db, key, "error", f"invalid payload: {e}", payload)
        raise HTTPException(status_code=400, detail=f"Invalid {key} payload: {e}")
    except Exception as e:  # 结构异常兜底，避免 500 暴露堆栈
        record_inbound(db, key, "error", f"parse failed: {type(e).__name__}", payload)
        raise HTTPException(status_code=400, detail=f"Failed to parse {key} payload: {type(e).__name__}")
    if not items:
        record_inbound(db, key, "ok", "no alerts", payload)
        return {"source": key, "created_alerts": 0, "deduped_alerts": 0, "resolved_alerts": 0,
                "silenced_alerts": 0, "suppressed_alerts": 0, "incident_ids": [], "new_incidents": [], "notified": []}
    res = ingest_normalized_alerts(db, key, items)
    summary = f"created={res['created_alerts']} deduped={res['deduped_alerts']} resolved={res['resolved_alerts']}"
    record_inbound(db, key, "ok", summary, payload)
    audit(f"webhook.{key}", detail=summary)
    return {"source": key, **res}
