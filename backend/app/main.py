from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import JSONResponse

from app.core.config import settings
from app.core.db import Base, engine
from app.api.routes import router
from app.api.asset_routes import router as asset_router
from app.api.remediation_routes import router as remediation_router
from app.api.ops_routes import router as ops_router
from app.api.auth_routes import router as auth_router
from app.api.modules_routes import router as modules_router
from app.api.insight_routes import router as insight_router
from app.api.webhook_routes import router as webhook_router
from app.api.integration_routes import router as integration_router
from app.api.metrics_routes import router as metrics_router
from app.api.rules_routes import router as rules_router
from app.api.notify_routes import router as notify_router

from app.core.migrate import upgrade_head
upgrade_head()


def _ensure_columns() -> None:
    """轻量迁移：老库缺的列在这里补齐（SQLite 场景）。"""
    if not settings.database_url.startswith("sqlite"):
        return
    with engine.begin() as conn:
        cols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(incidents)").fetchall()}
        if cols and "resolved_at" not in cols:
            conn.exec_driver_sql("ALTER TABLE incidents ADD COLUMN resolved_at DATETIME")
        if cols and "silenced" not in cols:
            conn.exec_driver_sql("ALTER TABLE incidents ADD COLUMN silenced BOOLEAN DEFAULT 0")
        if cols and "assignee" not in cols:
            conn.exec_driver_sql("ALTER TABLE incidents ADD COLUMN assignee VARCHAR(128)")
        if cols and "escalated_level" not in cols:
            conn.exec_driver_sql("ALTER TABLE incidents ADD COLUMN escalated_level INTEGER DEFAULT 0")
        acols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(alerts)").fetchall()}
        if acols and "silenced" not in acols:
            conn.exec_driver_sql("ALTER TABLE alerts ADD COLUMN silenced BOOLEAN DEFAULT 0")
        if acols and "suppressed" not in acols:
            conn.exec_driver_sql("ALTER TABLE alerts ADD COLUMN suppressed BOOLEAN DEFAULT 0")
        mcols = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(cms_metrics)").fetchall()}
        if mcols and "synthetic" not in mcols:
            conn.exec_driver_sql("ALTER TABLE cms_metrics ADD COLUMN synthetic BOOLEAN DEFAULT 0")


def _strip_title_prefixes() -> None:
    """历史数据迁移：去掉标题里重复的 [CRITICAL]/[WARNING] 前缀（徽标已展示级别）。"""
    import re
    pat = re.compile(r"\[(CRITICAL|CRIT|WARNING|WARN|INFO|ERROR)\]\s*", re.I)
    try:
        with engine.begin() as conn:
            for table in ("incidents", "remediation_plans", "ai_reports"):
                try:
                    from sqlalchemy import text as _text
                    rows = conn.execute(_text(f"SELECT id, title FROM {table}")).fetchall()
                except Exception:
                    continue
                for rid, title in rows:
                    if title and pat.search(title):
                        conn.execute(_text(f"UPDATE {table} SET title=:title WHERE id=:rid"), {"title": pat.sub("", title).strip(), "rid": rid})
    except Exception as e:  # 迁移失败不阻断启动
        print(f"[migrate] strip title prefixes skipped: {e}")


_ensure_columns()
_strip_title_prefixes()

app = FastAPI(title=settings.app_name)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
@app.middleware("http")
async def _auth_read_gate(request, call_next):
    """AUTH 开启时：除登录相关与健康检查外，所有 /api GET 需登录会话/服务 token（堵住匿名读取审计/报告/指令输出）。"""
    path = request.url.path
    if settings.auth_enabled and request.method in ("GET", "HEAD") and path.startswith("/api/"):
        allow = path.startswith("/api/auth/") or path in ("/api/health",)
        if not allow:
            from app.core.security import audit, principal_from_request
            if principal_from_request(request) is None:
                try:
                    audit("auth.unauthorized", "", detail=f"GET {path}")
                except Exception:
                    pass
                return JSONResponse({"detail": "Authentication required"}, status_code=401)
    return await call_next(request)


@app.middleware("http")
async def _bind_actor_context(request, call_next):
    """把请求身份（会话/服务 token）绑定到审计上下文：audit() 自动记录操作人真实身份/角色/IP/请求ID。"""
    import uuid
    from app.core.security import CURRENT_ACTOR, CURRENT_ROLE, CURRENT_IP, CURRENT_REQUEST_ID, principal_from_request
    rid = (request.headers.get("x-request-id") or uuid.uuid4().hex[:16])[:64]
    ip = (request.headers.get("x-real-ip") or (request.client.host if request.client else "") or "")[:64]
    try:
        p = principal_from_request(request)
        tok_a = CURRENT_ACTOR.set(p["name"] if p else (settings.operator_name if not settings.auth_enabled else None))
        tok_r = CURRENT_ROLE.set(str(p.get("role") or "") if p else ("admin" if not settings.auth_enabled else ""))
        tok_i = CURRENT_IP.set(ip)
        tok_id = CURRENT_REQUEST_ID.set(rid)
    except Exception:
        tok_a = CURRENT_ACTOR.set(None); tok_r = CURRENT_ROLE.set(None); tok_i = CURRENT_IP.set(ip); tok_id = CURRENT_REQUEST_ID.set(rid)
    try:
        resp = await call_next(request)
        resp.headers["X-Request-Id"] = rid
        return resp
    finally:
        for var, tok in ((CURRENT_ACTOR, locals().get('tok_a')), (CURRENT_ROLE, locals().get('tok_r')), (CURRENT_IP, locals().get('tok_i')), (CURRENT_REQUEST_ID, locals().get('tok_id'))):
            try:
                if tok is not None: var.reset(tok)
            except Exception:
                pass


@app.middleware("http")
async def _no_cache_frontend(request, call_next):
    """静态前端（html/css/js）每次重新校验，避免改了 CSS 浏览器还拿旧缓存。"""
    resp = await call_next(request)
    p = request.url.path
    if p == "/" or p.endswith((".html", ".css", ".js")):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


app.include_router(router, prefix="/api")
app.include_router(asset_router, prefix="/api")
app.include_router(remediation_router, prefix="/api")
app.include_router(ops_router, prefix="/api")
app.include_router(auth_router, prefix="/api")
app.include_router(modules_router, prefix="/api")
app.include_router(insight_router, prefix="/api")
app.include_router(webhook_router, prefix="/api")
app.include_router(integration_router, prefix="/api")
app.include_router(notify_router, prefix="/api")
app.include_router(metrics_router)
app.include_router(rules_router)



def _auto_seed_assets() -> None:
    """首启自动纳管资产（mock 扫描，按内置规则）；可用 ASSET_DEMO_SEED=false 关闭。"""
    if not settings.asset_demo_seed:
        return
    try:
        from app.core.db import SessionLocal
        from app.services.asset_service import ensure_seeded

        db = SessionLocal()
        try:
            ensure_seeded(db)
        finally:
            db.close()
    except Exception as e:  # 启动自愈，不因纳管失败阻断服务
        print(f"[assets] auto seed skipped: {e}")


_auto_seed_assets()


@app.on_event("startup")
async def _inspection_poller_startup():
    """定时巡检调度：INSPECTION_POLL_INTERVAL>0 时后台循环执行到期巡检计划。"""
    import asyncio
    if settings.inspection_poll_interval <= 0:
        return
    interval = max(10, int(settings.inspection_poll_interval))

    async def _loop():
        import asyncio as _aio
        from app.core.db import SessionLocal
        from app.services import inspection_service
        while True:
            await _aio.sleep(interval)

            def _run():
                db = SessionLocal()
                try:
                    return inspection_service.run_due(db)
                finally:
                    db.close()
            try:
                await _aio.to_thread.run_sync(_run)
            except Exception:
                pass
    asyncio.create_task(_loop())


@app.on_event("startup")
async def _zabbix_poller_startup():
    """Zabbix 拉模式：配置 ZABBIX_API_URL 且轮询间隔 > 0 时启动后台轮询。"""
    import asyncio
    from app.core.config import settings as _settings
    if not _settings.zabbix_api_url or _settings.zabbix_poll_interval <= 0:
        return
    interval = max(10, int(_settings.zabbix_poll_interval))

    async def _loop():
        from app.core.db import SessionLocal
        from app.services import zabbix_service
        while True:
            try:
                def _run():
                    db = SessionLocal()
                    try:
                        return zabbix_service.poll_once(db)
                    finally:
                        db.close()
                await asyncio.to_thread(_run)
            except Exception as e:  # 轮询失败不退出
                print(f"[zabbix] poll failed: {e}")
            await asyncio.sleep(interval)

    asyncio.create_task(_loop())


frontend_dir = Path(__file__).resolve().parents[2] / "frontend"
if frontend_dir.exists():
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
