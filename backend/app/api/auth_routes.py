"""登录/会话路由：登录页配置、DEMO 演示登录、通用 OIDC/SSO 登录、退出。"""
import hmac
import threading
import time

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.security import audit, require_role
from app.services import session_service

router = APIRouter()
COOKIE = "aiops_session"


def _cookie_set(resp, token: str, max_age: int | None = None) -> None:
    age = int(max_age if max_age is not None else settings.session_ttl_hours * 3600)
    resp.set_cookie(COOKIE, token, max_age=age, httponly=True, samesite="lax", path="/")


_DEMO_HITS: dict[str, list[float]] = {}
_DEMO_LOCK = threading.Lock()


def _demo_rate_ok(ip: str) -> bool:
    now = time.time()
    window = 600.0
    limit = max(1, int(settings.demo_login_max_per_10min))
    with _DEMO_LOCK:
        arr = [t for t in _DEMO_HITS.get(ip, []) if now - t < window]
        if len(arr) >= limit:
            _DEMO_HITS[ip] = arr
            return False
        arr.append(now)
        _DEMO_HITS[ip] = arr
        return True


def _read_token(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE)


@router.get("/auth/config")
def auth_config():
    return {
        "login_page_enabled": settings.login_page_enabled,
        "auth_enabled": settings.auth_enabled,
        "demo_enabled": True,
        "admin_login_enabled": bool(settings.admin_password),
        "sso_enabled": session_service.sso_enabled(),
        "sso_provider": session_service.sso_provider_name(),
    }


@router.get("/auth/me")
def auth_me(request: Request):
    sess = session_service.verify_session(_read_token(request))
    if not sess:
        return {"logged_in": False}
    return {"logged_in": True, "name": sess.get("name"), "role": sess.get("role"),
            "sub": sess.get("sub"), "expires_at": sess.get("exp")}


@router.post("/auth/demo-login")
def auth_demo_login(request: Request):
    ip = (request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown") or "unknown").split(",")[0].strip()
    if not _demo_rate_ok(ip):
        audit("auth.demo_login_rate_limited", ip, detail="429 too many demo logins")
        raise HTTPException(status_code=429, detail="DEMO 登录过于频繁，请稍后再试")
    s = session_service.demo_session()
    audit("auth.demo_login", s["sub"], detail=f"role={s['role']} ip={ip}", actor=s["name"])
    resp = JSONResponse({"token": s["token"], "name": s["name"], "role": s["role"], "expires_at": s["expires_at"]})
    _cookie_set(resp, s["token"], max_age=int(settings.demo_session_ttl_hours * 3600))
    return resp


@router.post("/auth/admin-login")
def auth_admin_login(request: Request, body: dict = Body(default={})):
    ip = (request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown") or "unknown").split(",")[0].strip()
    if not _demo_rate_ok(ip):
        audit("auth.admin_login_rate_limited", ip, detail="429 too many admin logins")
        raise HTTPException(status_code=429, detail="登录过于频繁，请稍后再试")
    pw = str((body or {}).get("password") or "")
    if not settings.admin_password:
        audit("auth.admin_login_disabled", ip, detail="admin_password not configured")
        raise HTTPException(status_code=400, detail="管理员密码未配置（请在 .env 设置 ADMIN_PASSWORD）")
    if not pw or not hmac.compare_digest(pw, settings.admin_password):
        audit("auth.admin_login_failed", ip, detail="bad password")
        raise HTTPException(status_code=401, detail="密码错误")
    s = session_service.make_session(sub="admin", name="管理员", role="admin", ttl_hours=settings.session_ttl_hours)
    audit("auth.admin_login", s["sub"], detail=f"role={s['role']} ip={ip}", actor=s["name"])
    resp = JSONResponse({"token": s["token"], "name": s["name"], "role": s["role"], "expires_at": s["expires_at"]})
    _cookie_set(resp, s["token"], max_age=int(settings.session_ttl_hours * 3600))
    return resp


@router.post("/auth/logout")
def auth_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@router.get("/auth/sso/start")
def auth_sso_start():
    if not session_service.sso_enabled():
        raise HTTPException(status_code=400, detail="SSO 未配置（需设置 SSO_AUTHORIZE_URL / SSO_TOKEN_URL / SSO_USERINFO_URL / SSO_CLIENT_ID）")
    state = session_service.make_state()
    audit("auth.sso_start", "", detail="redirect to IdP")
    return RedirectResponse(session_service.build_authorize_url(state), status_code=302)


@router.get("/auth/sso/callback")
def auth_sso_callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return RedirectResponse("/?sso_error=" + error, status_code=302)
    if not session_service.verify_state(state):
        return RedirectResponse("/?sso_error=state_invalid", status_code=302)
    if not code:
        return RedirectResponse("/?sso_error=code_missing", status_code=302)
    try:
        u = session_service.exchange_code(code)
    except Exception as e:
        audit("auth.sso_failed", "", detail=str(e)[:200])
        return RedirectResponse("/?sso_error=exchange_failed", status_code=302)
    role = session_service.resolve_sso_role(u.get("sub", ""), u.get("name", ""), u.get("email", ""))
    s = session_service.make_session(sub=u["sub"], name=u["name"], role=role)
    audit("auth.sso_login", u["sub"], detail=f"name={u['name']} role={role}", actor=u["name"] or u["sub"])
    resp = RedirectResponse("/", status_code=302)
    _cookie_set(resp, s["token"])
    return resp


def _masked_sso(cfg: dict, source: str) -> dict:
    return {
        "provider": cfg["provider"],
        "authorize_url": cfg["authorize_url"],
        "token_url": cfg["token_url"],
        "userinfo_url": cfg["userinfo_url"],
        "client_id": cfg["client_id"],
        "client_secret_set": bool(cfg["client_secret"]),
        "redirect_uri": cfg["redirect_uri"],
        "scopes": cfg["scopes"],
        "enabled": session_service.sso_enabled(),
        "source": source,
    }


@router.get("/auth/sso-config", dependencies=[Depends(require_role("admin"))])
def get_sso_config():
    cfg = session_service.runtime_sso()
    try:
        from app.core.db import SessionLocal as _SL
        from app.services import settings_store
        with _SL() as db:
            source = "db" if settings_store.get_value(db, "sso_config", None) is not None else "env"
    except Exception:
        source = "env"
    return _masked_sso(cfg, source)


@router.put("/auth/sso-config", dependencies=[Depends(require_role("admin"))])
def put_sso_config(body: dict = Body(default={})):
    """后台配置 SSO：写入 app_settings.sso_config（覆盖环境变量）；client_secret 留空不修改，clear_secret=true 清空。"""
    from app.services import settings_store

    cur = session_service.runtime_sso()
    new = dict(cur)
    for k in ("provider", "authorize_url", "token_url", "userinfo_url", "client_id", "redirect_uri", "scopes"):
        if k in body and body[k] is not None:
            new[k] = str(body[k]).strip()
    if body.get("clear_secret"):
        new["client_secret"] = ""
    elif body.get("client_secret"):
        new["client_secret"] = str(body["client_secret"]).strip()
    with SessionLocal() as db:
        settings_store.set_value(db, "sso_config", {k: new.get(k, "") for k in session_service.SSO_KEYS})
    audit("settings.sso_config_updated", "sso", detail=f"provider={new.get('provider')} enabled={bool(new.get('authorize_url') and new.get('token_url') and new.get('userinfo_url') and new.get('client_id'))}")
    return _masked_sso(new, "db")
