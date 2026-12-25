"""RBAC 权限与身份绑定测试：AUTH 默认开启 / viewer<operator<admin / 会话角色解析 / 审计 actor 绑定会话。"""
import os
import sys
import tempfile
import urllib.parse
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-rbac-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "true"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["REMEDIATION_MODE"] = "executable"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import Settings, settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.models import AuditLog  # noqa: E402
from app.services import session_service  # noqa: E402

settings.api_token = "svc-token"
settings.session_secret = "rbac-secret"
settings.rbac_admins = "admin-user"
settings.rbac_operators = "op-user"
settings.rbac_default_role = "viewer"
settings.demo_role = "operator"
settings.sso_authorize_url = "https://idp.example/auth"
settings.sso_token_url = "https://idp.example/token"
settings.sso_userinfo_url = "https://idp.example/me"
settings.sso_client_id = "cid"
settings.sso_redirect_uri = ""
settings.public_base_url = "http://127.0.0.1:8081"

PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


def _sso_login(client, sub, name):
    orig = session_service.exchange_code
    session_service.exchange_code = lambda code: {"sub": sub, "name": name}
    try:
        r = client.get("/api/auth/sso/start", follow_redirects=False)
        state = urllib.parse.parse_qs(urllib.parse.urlparse(r.headers["location"]).query)["state"][0]
        r2 = client.get(f"/api/auth/sso/callback?code=abc&state={urllib.parse.quote(state)}", follow_redirects=False)
        assert r2.status_code == 302 and r2.headers.get("location") == "/"
    finally:
        session_service.exchange_code = orig
    return client.get("/api/auth/me").json()


# 1) AUTH 默认开启
check("default.auth_enabled_true", Settings.model_fields["auth_enabled"].default is True)
check("default.demo_role_viewer", Settings.model_fields["demo_role"].default == "viewer"
      and Settings.model_fields["demo_risk_bypass"].default is False)
check("default.rbac_default_viewer", Settings.model_fields["rbac_default_role"].default == "viewer")
check("role.resolve_unit",
      session_service.resolve_sso_role("s1", "admin-user") == "admin"
      and session_service.resolve_sso_role("s2", "OP-USER") == "operator"
      and session_service.resolve_sso_role("s3", "someone") == "viewer")

# 2) 匿名：读开放（GET），写 401
anon = TestClient(app)
check("anon.read_401", anon.get("/api/ops/runs").status_code == 401)
check("anon.sensitive_reads_401", anon.get("/api/audit").status_code == 401 and anon.get("/api/reports/periodic?days=7").status_code == 401
      and anon.get("/api/knowledge/search?q=x").status_code == 401 and anon.get("/api/sla/overview").status_code == 401)
check("anon.config_public", anon.get("/api/auth/config").status_code == 200 and anon.get("/api/health").status_code == 200)
check("anon.write_401", anon.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"}).status_code == 401)
check("config.auth_enabled", anon.get("/api/auth/config").json()["auth_enabled"] is True)

# 3) DEMO 登录 = operator
demo = TestClient(app)
r = demo.post("/api/auth/demo-login")
dj = r.json()
check("demo.role_operator", dj["role"] == "operator" and "token" in dj, str(dj)[:120])
dh = {"Authorization": f"Bearer {dj['token']}"}
check("demo.me", demo.get("/api/auth/me", headers=dh).json()["role"] == "operator")
r = demo.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"}, headers=dh)
check("operator.write_ops_ok", r.status_code == 200 and r.json()["status"] == "succeeded", r.text[:160])
r = demo.put("/api/auth/sso-config", json={"provider": "hack"}, headers=dh)
check("operator.admin_sso_forbidden", r.status_code == 403 and "权限不足" in r.json()["detail"])
check("operator.admin_prune_forbidden", demo.post("/api/maintenance/prune?dry_run=true", headers=dh).status_code == 403)
check("operator.admin_channel_forbidden", demo.post("/api/notify/channels", json={"name": "x", "provider": "wecom", "webhook_url": "https://example.com/h"}, headers=dh).status_code == 403)
check("operator.admin_notify_test_forbidden", demo.post("/api/settings/notify/test", headers=dh).status_code == 403)
check("operator.admin_demo_seed_forbidden", demo.post("/api/demo/seed", headers=dh).status_code == 403)

# 4) SSO 未命中名单 = viewer（只读）
viewer = TestClient(app)
me_v = _sso_login(viewer, "u-v", "viewer-x")
check("sso_viewer.me", me_v.get("logged_in") is True and me_v.get("role") == "viewer", str(me_v))
check("viewer.read_ok", viewer.get("/api/ops/runs").status_code == 200)
r = viewer.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"})
check("viewer.write_forbidden", r.status_code == 403 and "权限不足" in r.json()["detail"], r.text[:160])
check("viewer.feedback_forbidden", viewer.post("/api/incidents/1/feedback", json={"verdict": "false_positive"}).status_code in (403, 404))

# 5) SSO 命中 operators 名单 = operator
op = TestClient(app)
me_o = _sso_login(op, "u-o", "op-user")
check("sso_operator.role", me_o.get("role") == "operator")
check("sso_operator.write_ok", op.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-02"}).status_code == 200)
check("sso_operator.admin_forbidden", op.put("/api/auth/sso-config", json={"provider": "x"}).status_code == 403)

# 6) SSO 命中 admins 名单 = admin
adm = TestClient(app)
me_a = _sso_login(adm, "u-a", "admin-user")
check("sso_admin.role", me_a.get("role") == "admin")
r = adm.put("/api/auth/sso-config", json={"provider": "Admin OIDC", "authorize_url": "https://idp.example/auth",
                                           "token_url": "https://idp.example/token", "userinfo_url": "https://idp.example/me",
                                           "client_id": "cid"})
check("admin.sso_config_ok", r.status_code == 200 and r.json()["provider"] == "Admin OIDC", r.text[:160])
check("admin.prune_ok", adm.post("/api/maintenance/prune?dry_run=true").status_code == 200)
r = adm.post("/api/notify/channels", json={"name": "ops", "provider": "wecom", "webhook_url": "https://example.com/hook"})
check("admin.channel_ok", r.status_code == 200, r.text[:160])

# 7) 服务 token = admin
svc = TestClient(app, headers={"X-API-Token": "svc-token"})
check("service_token.admin_ok", svc.put("/api/auth/sso-config", json={"provider": "Svc OIDC"}).status_code == 200)

# 8) 审计 actor 绑定会话身份 + 越权尝试留痕
with SessionLocal() as db:
    rows = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(120).all()
    ops_by_demo = [a for a in rows if a.action == "ops.run.create" and a.actor == "演示用户"]
    ops_by_op = [a for a in rows if a.action == "ops.run.create" and a.actor == "op-user"]
    denied = [a for a in rows if a.action == "auth.rbac_denied"]
    sso_audits = [a for a in rows if a.action == "auth.sso_login" and a.actor == "admin-user"]
check("audit.actor_session_demo", len(ops_by_demo) >= 1, str([(a.action, a.actor) for a in rows[:5]]))
check("audit.actor_session_sso", len(ops_by_op) >= 1)
check("audit.rbac_denied_logged", len(denied) >= 3 and any("viewer" in (a.detail or "") for a in denied), str([a.detail for a in denied[:3]]))
check("audit.sso_login_actor", len(sso_audits) >= 1)

# 9) DEMO 默认 viewer（安全默认）：切换 demo_role 后 demo 登录只读
settings.demo_role = "viewer"
dv = TestClient(app)
djv = dv.post("/api/auth/demo-login").json()
check("demo.default_viewer", djv["role"] == "viewer")
check("demo.viewer_write_403", dv.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"},
                                        headers={"Authorization": f"Bearer {djv['token']}"}).status_code == 403)
settings.demo_role = "operator"

# 10) 入站 webhook：配了签名密钥后只验签，不再要求 token
import hashlib as _hl, hmac as _hm, json as _json, time as _time
settings.webhook_signing_secret = ""
r = anon.post("/api/webhooks/generic", json={"alerts": []})
check("webhook.legacy_requires_token", r.status_code == 401)
settings.webhook_signing_secret = "whsec-test"
ts = str(int(_time.time()))
body = _json.dumps({"alerts": [{"alertname": "SigTest", "service": "sig-svc", "status": "firing",
                                "severity": "warning", "cluster": "sig-c", "startsAt": "2026-12-24T00:00:00Z"}]}).encode()
sig = _hm.new(b"whsec-test", f"{ts}.".encode() + body, _hl.sha256).hexdigest()
r = anon.post("/api/webhooks/generic", content=body, headers={"Content-Type": "application/json",
              "X-Timestamp": ts, "X-Signature": sig})
check("webhook.signature_only_ok", r.status_code == 200, r.text[:200])
r2 = anon.post("/api/webhooks/generic", content=body, headers={"Content-Type": "application/json",
               "X-Timestamp": ts, "X-Signature": sig})
check("webhook.signature_replay_409", r2.status_code == 409, str(r2.status_code))
r3 = anon.post("/api/webhooks/generic", content=body, headers={"Content-Type": "application/json"})
check("webhook.signature_missing_401", r3.status_code == 401)
settings.webhook_signing_secret = ""

# 11) /api/audit 仅 admin；/api/settings 需 operator；DEMO 登录频控
check("settings.viewer_403", viewer.get("/api/settings").status_code == 403 and viewer.get("/api/audit").status_code == 403)
check("traffic.viewer_ok", viewer.get("/api/analytics/traffic?days=7").status_code == 200)
check("settings.public_ok", viewer.get("/api/settings/public").status_code == 200 and "data_mode" in viewer.get("/api/settings/public").json()
      and anon.get("/api/settings/public").status_code == 401)
check("settings.operator_ok_audit_forbidden", op.get("/api/settings").status_code == 200 and op.get("/api/audit").status_code == 403)
check("audit.admin_ok", adm.get("/api/audit").status_code == 200)
c_svc = TestClient(app, headers={"X-API-Token": "svc-token"})
check("audit.service_token_ok", c_svc.get("/api/audit").status_code == 200)
import app.api.auth_routes as _ar
_ar._DEMO_HITS.clear()
settings.demo_login_max_per_10min = 2
r1 = anon.post("/api/auth/demo-login"); r2 = anon.post("/api/auth/demo-login"); r3 = anon.post("/api/auth/demo-login")
check("demo.rate_limit_429", r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 429, f"{r1.status_code}/{r2.status_code}/{r3.status_code}")
settings.demo_login_max_per_10min = 10
_ar._DEMO_HITS.clear()
check("demo.default_ttl_4h", Settings.model_fields["demo_session_ttl_hours"].default == 4)

print(f"\nRBAC 权限与身份绑定全部通过：{len(PASSED)} 项")
