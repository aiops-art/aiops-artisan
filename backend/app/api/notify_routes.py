"""通知渠道管理 API（多渠道 + 路由）：GET/POST/PUT/DELETE /api/notify/channels + 测试发送。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import audit, require_token, require_role
from app.models.models import NotificationChannel
from app.services import notifier

router = APIRouter()

PROVIDERS = {"feishu", "lark", "dingtalk", "wecom", "slack", "webhook", "generic"}
SEVERITIES = {"info", "warning", "critical"}


class ChannelIn(BaseModel):
    name: str = ""
    provider: str = "feishu"
    webhook_url: str = ""
    secret: str = ""
    min_severity: str = "info"
    clusters: str = "*"
    services: str = "*"
    events: str = "firing,resolved,risk_approval"
    enabled: bool = True


def _out(ch: NotificationChannel) -> dict:
    return {
        "id": ch.id, "name": ch.name, "provider": ch.provider,
        "webhook_url": ch.webhook_url, "secret_configured": bool(ch.secret),
        "min_severity": ch.min_severity, "clusters": ch.clusters, "services": ch.services,
        "events": ch.events, "enabled": ch.enabled,
        "created_at": ch.created_at.isoformat() if ch.created_at else None,
    }


def _validate(payload: ChannelIn) -> None:
    if payload.provider not in PROVIDERS:
        raise HTTPException(status_code=400, detail=f"provider must be one of {sorted(PROVIDERS)}")
    url = (payload.webhook_url or "").strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(status_code=400, detail="webhook_url must start with http:// or https://")
    if (payload.min_severity or "").lower() not in SEVERITIES:
        raise HTTPException(status_code=400, detail="min_severity must be info / warning / critical")


@router.get("/notify/channels")
def list_channels(db: Session = Depends(get_db)):
    rows = db.query(NotificationChannel).order_by(NotificationChannel.id.asc()).all()
    return {"channels": [_out(c) for c in rows], "legacy_env_configured": bool(notifier.settings.notify_enabled and notifier.settings.notify_webhook_url)}


@router.post("/notify/channels", dependencies=[Depends(require_role("admin"))])
def create_channel(payload: ChannelIn, db: Session = Depends(get_db)):
    _validate(payload)
    ch = NotificationChannel(
        name=(payload.name or payload.provider).strip()[:128], provider=("feishu" if payload.provider == "lark" else payload.provider),
        webhook_url=payload.webhook_url.strip(), secret=payload.secret or "",
        min_severity=payload.min_severity.lower(), clusters=payload.clusters or "*",
        services=payload.services or "*", events=payload.events or "firing,resolved,risk_approval",
        enabled=bool(payload.enabled),
    )
    db.add(ch); db.commit(); db.refresh(ch)
    audit("notify.channel.create", str(ch.id), detail=f"{ch.provider} {ch.name} min_sev={ch.min_severity}")
    return _out(ch)


@router.put("/notify/channels/{channel_id}", dependencies=[Depends(require_role("admin"))])
def update_channel(channel_id: int, payload: ChannelIn, db: Session = Depends(get_db)):
    ch = db.get(NotificationChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")
    _validate(payload)
    ch.name = (payload.name or payload.provider).strip()[:128]
    ch.provider = "feishu" if payload.provider == "lark" else payload.provider
    ch.webhook_url = payload.webhook_url.strip()
    if payload.secret:  # 留空表示不修改已有密钥
        ch.secret = payload.secret
    ch.min_severity = payload.min_severity.lower()
    ch.clusters = payload.clusters or "*"
    ch.services = payload.services or "*"
    ch.events = payload.events or "firing,resolved,risk_approval"
    ch.enabled = bool(payload.enabled)
    db.commit(); db.refresh(ch)
    audit("notify.channel.update", str(ch.id), detail=f"{ch.provider} {ch.name} enabled={ch.enabled}")
    return _out(ch)


@router.delete("/notify/channels/{channel_id}", dependencies=[Depends(require_role("admin"))])
def delete_channel(channel_id: int, db: Session = Depends(get_db)):
    ch = db.get(NotificationChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")
    db.delete(ch); db.commit()
    audit("notify.channel.delete", str(channel_id))
    return {"ok": True}


@router.post("/notify/channels/{channel_id}/test", dependencies=[Depends(require_role("admin"))])
def test_channel(channel_id: int, db: Session = Depends(get_db)):
    ch = db.get(NotificationChannel, channel_id)
    if not ch:
        raise HTTPException(status_code=404, detail="Channel not found")
    res = notifier.send_via_channel(ch, "[AIOps Artisan] 通知渠道测试", f"渠道 {ch.name}（{ch.provider}）测试消息")
    audit("notify.channel.test", str(channel_id), detail=f"sent={res.get('sent')} {res.get('reason') or ''}"[:200])
    return res
