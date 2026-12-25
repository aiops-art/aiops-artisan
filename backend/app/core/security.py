import contextvars
import json
import uuid

from fastapi import Header, HTTPException, Request

from app.core.config import settings
from app.models.models import AuditLog
from app.core.db import SessionLocal

ROLE_LEVELS = {"viewer": 1, "operator": 2, "admin": 3}
# 当前请求主体（中间件按会话/服务 token 绑定；audit() 未显式传 actor 时取它）
CURRENT_ACTOR: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_actor", default=None)
CURRENT_ROLE: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_role", default=None)
CURRENT_IP: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_ip", default=None)
CURRENT_REQUEST_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_request_id", default=None)


def principal_from_request(request: Request, x_api_token: str | None = None) -> dict | None:
    """解析请求身份；AUTH_ENABLED=false 时返回 None（未鉴权开放模式）。"""
    if not settings.auth_enabled:
        return None
    if x_api_token is None:
        x_api_token = request.headers.get("x-api-token")
    if settings.api_token and x_api_token == settings.api_token:
        return {"role": "admin", "name": settings.operator_name or "api-token", "sub": "api-token"}
    from app.services import session_service
    tok = None
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
    if not tok:
        tok = request.cookies.get("aiops_session")
    sess = session_service.verify_session(tok)
    if not sess:
        return None
    return {"role": str(sess.get("role") or "viewer"), "name": sess.get("name") or sess.get("sub") or "user",
            "sub": sess.get("sub") or ""}


def require_token(request: Request, x_api_token: str | None = Header(default=None),
                  authorization: str | None = Header(default=None)) -> None:
    """AUTH_ENABLED 时校验：服务 token（X-API-Token）或登录会话（Bearer / aiops_session cookie）。"""
    if not settings.auth_enabled:
        return
    if principal_from_request(request, x_api_token) is None:
        try:
            audit("auth.unauthorized", "", detail=f"{request.method} {request.url.path}")
        except Exception:
            pass
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Token / session")


def webhook_auth(request: Request, x_api_token: str | None = Header(default=None)) -> None:
    """入站 Webhook 鉴权：配了 WEBHOOK_SIGNING_SECRET 时由 HMAC 验签负责（不再要求 token）；
    未配签名时沿用 AUTH/服务 token 校验；AUTH 关闭时开放。"""
    if settings.webhook_signing_secret:
        return
    require_token(request, x_api_token)


def require_role(min_role: str = "operator"):
    """RBAC 依赖：要求主体角色 >= min_role（viewer < operator < admin）。AUTH_ENABLED=false 时放行。"""
    need = ROLE_LEVELS.get(min_role, 2)

    def _dep(request: Request, x_api_token: str | None = Header(default=None)) -> dict:
        if not settings.auth_enabled:
            return {"role": "admin", "name": settings.operator_name or "system", "sub": "open"}
        p = principal_from_request(request, x_api_token)
        if p is None:
            try:
                audit("auth.unauthorized", "", detail=f"{request.method} {request.url.path}")
            except Exception:
                pass
            raise HTTPException(status_code=401, detail="Invalid or missing X-API-Token / session")
        role = str(p.get("role") or "viewer")
        if ROLE_LEVELS.get(role, 0) < need:
            try:
                audit("auth.rbac_denied", "", detail=f"role={role} need={min_role} path={request.url.path}")
            except Exception:
                pass
            raise HTTPException(status_code=403, detail=f"权限不足：需要 {min_role} 及以上角色（当前 {role}）")
        return p

    return _dep


def _json_text(v) -> str:
    if v is None or v == "":
        return ""
    if isinstance(v, str):
        return v
    try:
        return json.dumps(v, ensure_ascii=False, default=str)
    except Exception:
        return str(v)


def audit(action: str, target: str = "", detail: str = "", actor: str | None = None,
          *, role: str | None = None, source_ip: str | None = None, request_id: str | None = None,
          result: str = "ok", before=None, after=None) -> None:
    actor = actor or CURRENT_ACTOR.get() or settings.operator_name or "system"
    role = role or CURRENT_ROLE.get() or ""
    source_ip = source_ip or CURRENT_IP.get() or ""
    request_id = request_id or CURRENT_REQUEST_ID.get() or uuid.uuid4().hex[:16]
    db = SessionLocal()
    try:
        db.add(AuditLog(action=action, target=target, detail=detail, actor=actor,
                        role=role, source_ip=source_ip, request_id=request_id,
                        result=result or "ok",
                        before_json=_json_text(before), after_json=_json_text(after)))
        db.commit()
    finally:
        db.close()
