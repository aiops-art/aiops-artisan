"""登录会话（DEMO / SSO）+ OIDC 授权码流程辅助。无第三方依赖。"""
import base64
import hashlib
import hmac
import json
import time
import urllib.parse

import httpx

from app.core.config import settings


def _secret() -> str:
    from app.core.runtime_secrets import get_secret
    return settings.session_secret or settings.api_token or settings.risk_approval_secret or get_secret("session_secret")


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(payload_b64: str, ns: str = "session") -> str:
    return hmac.new(_secret().encode(), f"{ns}.{payload_b64}".encode(), hashlib.sha256).hexdigest()[:40]


def make_session(sub: str, name: str, role: str, ttl_hours: int | None = None) -> dict:
    ttl = settings.session_ttl_hours if ttl_hours is None else ttl_hours
    now = int(time.time())
    payload = {"sub": sub, "name": name, "role": role, "iat": now, "exp": now + int(ttl * 3600)}
    pb = _b64e(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode())
    token = f"{pb}.{_sign(pb)}"
    return {"token": token, "name": name, "role": role, "sub": sub, "expires_at": payload["exp"]}


def verify_session(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    pb, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(_sign(pb), sig):
        return None
    try:
        payload = json.loads(_b64d(pb))
    except Exception:
        return None
    if int(payload.get("exp") or 0) < int(time.time()):
        return None
    return payload


def demo_session() -> dict:
    role = (settings.demo_role or "operator").strip().lower()
    if role not in ("viewer", "operator", "admin"):
        role = "operator"
    return make_session(sub="demo", name="演示用户", role=role, ttl_hours=settings.demo_session_ttl_hours)


def resolve_sso_role(sub: str, name: str, email: str = "") -> str:
    """按 RBAC_ADMINS / RBAC_OPERATORS 名单解析 SSO 用户角色；未命中走 RBAC_DEFAULT_ROLE。"""
    ids = {str(x).strip().lower() for x in (sub, name, email) if x}

    def _matched(raw: str) -> bool:
        return bool(ids & {x.strip().lower() for x in (raw or "").split(",") if x.strip()})

    if _matched(settings.rbac_admins):
        return "admin"
    if _matched(settings.rbac_operators):
        return "operator"
    role = (settings.rbac_default_role or "viewer").strip().lower()
    return role if role in ("viewer", "operator", "admin") else "viewer"


# ---------------- SSO (OIDC authorization code) ----------------
SSO_KEYS = ("provider", "authorize_url", "token_url", "userinfo_url", "client_id", "client_secret", "redirect_uri", "scopes")


def _env_sso() -> dict:
    return {
        "provider": settings.sso_provider or "SSO",
        "authorize_url": settings.sso_authorize_url or "",
        "token_url": settings.sso_token_url or "",
        "userinfo_url": settings.sso_userinfo_url or "",
        "client_id": settings.sso_client_id or "",
        "client_secret": settings.sso_client_secret or "",
        "redirect_uri": settings.sso_redirect_uri or "",
        "scopes": settings.sso_scopes or "openid profile email",
    }


def runtime_sso() -> dict:
    """DB app_settings.sso_config 覆盖环境变量；DB 里显式空串也覆盖（可在后台清空字段）。"""
    try:
        from app.core.db import SessionLocal
        from app.services import settings_store
        with SessionLocal() as db:
            over = settings_store.get_value(db, "sso_config", None)
    except Exception:
        over = None
    cfg = _env_sso()
    if isinstance(over, dict):
        for k in SSO_KEYS:
            if k in over and over[k] is not None:
                cfg[k] = str(over[k])
    return cfg


def sso_enabled() -> bool:
    c = runtime_sso()
    return bool(c["authorize_url"] and c["token_url"] and c["userinfo_url"] and c["client_id"])


def sso_provider_name() -> str:
    return runtime_sso()["provider"] or "SSO"


def sso_redirect() -> str:
    c = runtime_sso()
    if c["redirect_uri"]:
        return c["redirect_uri"]
    base = (settings.public_base_url or "http://127.0.0.1:8081").rstrip("/")
    return base + "/api/auth/sso/callback"


def make_state() -> str:
    exp = int(time.time()) + 600
    pb = _b64e(json.dumps({"exp": exp, "n": _b64e(hashlib.sha256(str(time.time_ns()).encode()).digest()[:8])}, separators=(",", ":")).encode())
    return f"{pb}.{_sign(pb, ns='sso-state')}"


def verify_state(state: str | None) -> bool:
    if not state or "." not in state:
        return False
    pb, sig = state.rsplit(".", 1)
    if not hmac.compare_digest(_sign(pb, ns="sso-state"), sig):
        return False
    try:
        payload = json.loads(_b64d(pb))
    except Exception:
        return False
    return int(payload.get("exp") or 0) >= int(time.time())


def build_authorize_url(state: str) -> str:
    c = runtime_sso()
    q = {
        "client_id": c["client_id"],
        "redirect_uri": sso_redirect(),
        "response_type": "code",
        "scope": c["scopes"],
        "state": state,
    }
    sep = "&" if "?" in c["authorize_url"] else "?"
    return c["authorize_url"] + sep + urllib.parse.urlencode(q)


def exchange_code(code: str) -> dict:
    """授权码换 token 并取用户信息；返回 {"sub","name"}。"""
    if not sso_enabled():
        raise RuntimeError("SSO 未配置")
    c = runtime_sso()
    with httpx.Client(timeout=10) as client:
        r = client.post(c["token_url"], json={
            "grant_type": "authorization_code", "code": code,
            "client_id": c["client_id"], "client_secret": c["client_secret"],
            "redirect_uri": sso_redirect(),
        }, headers={"Accept": "application/json"})
        r.raise_for_status()
        tok = r.json()
        access = tok.get("access_token") or tok.get("accessToken")
        if not access:
            raise RuntimeError("SSO token 响应缺 access_token")
        r2 = client.get(c["userinfo_url"], headers={"Authorization": f"Bearer {access}", "Accept": "application/json"})
        r2.raise_for_status()
        u = r2.json()
    sub = str(u.get("sub") or u.get("id") or u.get("user_id") or u.get("email") or "")
    name = str(u.get("name") or u.get("nickname") or u.get("preferred_username") or u.get("email") or sub)
    if not sub:
        raise RuntimeError("SSO userinfo 缺用户标识")
    return {"sub": sub, "name": name}
