"""高危动作 IM 人工审批：带过期时间的 HMAC 签名链接（飞书/钉钉/企微均可点）。"""
import hashlib
import hmac
import time

from app.core.config import settings


def _secret() -> str:
    from app.core.runtime_secrets import get_secret
    return settings.risk_approval_secret or settings.remediation_signing_secret or get_secret("risk_approval_secret")


def make_token(plan_id: int, ttl_minutes: int | None = None, ns: str = "risk-approval") -> str:
    ttl = settings.risk_approval_ttl_minutes if ttl_minutes is None else ttl_minutes
    exp = int(time.time()) + int(ttl) * 60
    sig = hmac.new(_secret().encode(), f"{ns}:{plan_id}:{exp}".encode(), hashlib.sha256).hexdigest()[:24]
    return f"{exp}.{sig}"


def verify_token(plan_id: int, token: str, ns: str = "risk-approval") -> tuple[bool, str]:
    if not token or "." not in token:
        return False, "malformed token"
    exp_s, sig = token.split(".", 1)
    try:
        exp = int(exp_s)
    except ValueError:
        return False, "malformed token"
    good = hmac.new(_secret().encode(), f"{ns}:{plan_id}:{exp}".encode(), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(good, sig):
        return False, "invalid signature"
    if exp < int(time.time()):
        return False, "token expired"
    return True, ""


def build_urls(plan_id: int, token: str, ns: str = "risk-approval") -> tuple[str, str]:
    base = (settings.public_base_url or "http://127.0.0.1:8081").rstrip("/")
    if ns == "ops-risk":
        q = f"/api/ops/runs/{plan_id}/risk-approval"
    else:
        q = f"/api/remediation/plans/{plan_id}/risk-approval"
    return f"{base}{q}?decision=approve&token={token}", f"{base}{q}?decision=reject&token={token}"
