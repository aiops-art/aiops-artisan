"""IM 快捷操作链接（事件确认 / 解决）：HMAC 签名 + 两步确认页。"""
import hashlib
import hmac
import time
import urllib.parse

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import audit
from app.models.models import Evidence, ImActionUse, Incident
from app.services import incident_engine

VALID_ACTIONS = ("ack", "acknowledge", "resolve")
ACTION_LABEL = {"ack": "确认认领", "acknowledge": "确认认领", "resolve": "标记解决"}


def _secret() -> str:
    from app.core.runtime_secrets import get_secret
    return settings.risk_approval_secret or settings.remediation_signing_secret or get_secret("risk_approval_secret")


def make_token(incident_id: int, action: str, ttl_minutes: int = 1440) -> str:
    exp = int(time.time()) + int(ttl_minutes) * 60
    sig = hmac.new(_secret().encode(), f"im-action:{incident_id}:{action}:{exp}".encode(), hashlib.sha256).hexdigest()[:24]
    return f"{exp}.{sig}"


def verify_token(incident_id: int, action: str, token: str | None) -> tuple[bool, str]:
    if not token or "." not in token:
        return False, "malformed token"
    exp_s, sig = token.split(".", 1)
    try:
        exp = int(exp_s)
    except ValueError:
        return False, "malformed token"
    good = hmac.new(_secret().encode(), f"im-action:{incident_id}:{action}:{exp}".encode(), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(good, sig):
        return False, "invalid signature"
    if exp < int(time.time()):
        return False, "token expired"
    return True, ""


def build_url(incident_id: int, action: str, ttl_minutes: int = 1440) -> str:
    base = (settings.public_base_url or "http://127.0.0.1:8081").rstrip("/")
    tok = make_token(incident_id, action, ttl_minutes)
    return f"{base}/api/incidents/{incident_id}/im-action?action={action}&token={urllib.parse.quote(tok)}"


def build_links(incident_id: int) -> dict:
    return {"ack_url": build_url(incident_id, "ack"), "resolve_url": build_url(incident_id, "resolve"),
            "ttl_minutes": 1440}


def apply_action(db: Session, incident: Incident, action: str, actor: str) -> tuple[str, str]:
    actor = actor or "im-user"
    if action not in VALID_ACTIONS:
        raise ValueError("action 必须是 ack 或 resolve")
    if incident.status == "resolved":
        raise ValueError("事件已解决，无需操作")
    title = ACTION_LABEL.get(action, action)
    if action in ("ack", "acknowledge"):
        if incident.status == "ack":
            return title, f"事件 #{incident.id} 已处于已确认状态（{actor}），无需重复操作。"
        incident.status = "ack"
        db.add(Evidence(incident_id=incident.id, type="action", source="im",
                        content=f"Incident acknowledged via IM by {actor}"))
        db.commit()
        audit("incident.im_ack", str(incident.id), detail=f"by={actor}", actor=actor)
        return title, f"事件 #{incident.id} 已确认认领（{actor}）。"
    incident_engine.resolve_incident_manually(db, incident, actor=actor)
    audit("incident.im_resolve", str(incident.id), detail=f"by={actor}", actor=actor)
    return title, f"事件 #{incident.id} 已标记解决（{actor}），已触发复盘沉淀。"


def token_used(db, token: str) -> bool:
    return db.query(ImActionUse).filter(ImActionUse.token == token).first() is not None


def mark_token_used(db: Session, incident_id: int, action: str, token: str) -> None:
    db.add(ImActionUse(incident_id=incident_id, action=action, token=token))
    db.commit()
