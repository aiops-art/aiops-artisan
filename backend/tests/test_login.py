"""登录页（SSO + DEMO 模式）测试：会话签发/校验、AUTH 开启后的会话鉴权、SSO 授权码流程。"""
import os
import sys
import tempfile
import urllib.parse
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-login-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "true"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["REMEDIATION_MODE"] = "executable"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.models import AuditLog  # noqa: E402
from app.services import session_service  # noqa: E402

settings.demo_role = "operator"  # 测试沿用旧 DEMO 角色（新默认 viewer 见 test_rbac）
settings.api_token = "svc-token"
settings.session_secret = "sess-secret"
settings.sso_authorize_url = ""
settings.sso_token_url = ""
settings.sso_userinfo_url = ""
settings.sso_client_id = ""
settings.sso_redirect_uri = ""
settings.public_base_url = "http://127.0.0.1:8081"

PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


c = TestClient(app)
r = c.get("/api/auth/config")
cfg = r.json()
check("config", r.status_code == 200 and cfg["login_page_enabled"] is True and cfg["auth_enabled"] is True
      and cfg["demo_enabled"] is True and cfg["sso_enabled"] is False, str(cfg))
check("me.anon", c.get("/api/auth/me").json() == {"logged_in": False})
r = c.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"})
check("auth.no_creds_401", r.status_code == 401)

# ---- DEMO 演示模式 ----
r = c.post("/api/auth/demo-login")
d = r.json()
check("demo.login", r.status_code == 200 and d["role"] == "operator" and d["name"] == "演示用户" and d["token"], str(d)[:120])
check("demo.cookie_set", "aiops_session" in r.cookies or "aiops_session" in (r.headers.get("set-cookie") or ""))
me = c.get("/api/auth/me").json()
check("demo.me_cookie", me.get("logged_in") is True and me.get("role") == "operator" and me.get("name") == "演示用户")
tok = d["token"]

# Bearer 方式（无 cookie 客户端）
c2 = TestClient(app)
r = c2.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"}, headers={"Authorization": f"Bearer {tok}"})
check("demo.bearer_write", r.status_code == 200 and r.json()["status"] == "succeeded", r.text[:160])
me2 = c2.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
check("demo.bearer_me", me2.get("logged_in") is True)

# 服务 token 仍可用
c3 = TestClient(app)
r = c3.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-02"}, headers={"X-API-Token": "svc-token"})
check("service_token_ok", r.status_code == 200 and r.json()["status"] == "succeeded")

# 无效 / 过期 / 篡改 token
c4 = TestClient(app)
check("bad_token_me", c4.get("/api/auth/me", headers={"Authorization": "Bearer abc.def"}).json() == {"logged_in": False})
check("bad_token_write_401", c4.post("/api/ops/runs", json={}, headers={"Authorization": "Bearer abc.def"}).status_code == 401)
expired = session_service.make_session("x", "x", "operator", ttl_hours=-1)["token"]
check("expired_token", c4.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"}).json() == {"logged_in": False})
tampered = tok[:-1] + ("0" if tok[-1] != "0" else "1")
check("tampered_token", c4.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered}"}).json() == {"logged_in": False})

# logout
r = c.post("/api/auth/logout")
check("logout", r.status_code == 200 and c.get("/api/auth/me").json() == {"logged_in": False})

# ---- SSO ----
r = c.get("/api/auth/sso/start", follow_redirects=False)
check("sso.not_configured", r.status_code == 400 and "SSO 未配置" in r.json()["detail"])

settings.sso_provider = "Authing OIDC"
settings.sso_authorize_url = "https://idp.example/oidc/auth"
settings.sso_token_url = "https://idp.example/oidc/token"
settings.sso_userinfo_url = "https://idp.example/oidc/me"
settings.sso_client_id = "cid-123"
settings.sso_client_secret = "csec"
cfg2 = c.get("/api/auth/config").json()
check("sso.config_enabled", cfg2["sso_enabled"] is True and cfg2["sso_provider"] == "Authing OIDC")
r = c.get("/api/auth/sso/start", follow_redirects=False)
loc = r.headers.get("location", "")
q = urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)
check("sso.start_redirect", r.status_code == 302 and loc.startswith("https://idp.example/oidc/auth?")
      and q.get("client_id") == ["cid-123"] and q.get("response_type") == ["code"]
      and q.get("redirect_uri") == ["http://127.0.0.1:8081/api/auth/sso/callback"] and q.get("state"), loc[:200])
state = q["state"][0]
check("sso.state_verify", session_service.verify_state(state) and not session_service.verify_state(state[:-2] + "aa"))

called = {}
orig_exchange = session_service.exchange_code


def fake_exchange(code):
    called["code"] = code
    return {"sub": "u-1", "name": "张三"}


session_service.exchange_code = fake_exchange
r = c.get(f"/api/auth/sso/callback?code=abc&state={urllib.parse.quote(state)}", follow_redirects=False)
check("sso.callback_redirect", r.status_code == 302 and r.headers.get("location") == "/" and called.get("code") == "abc")
me3 = c.get("/api/auth/me").json()
check("sso.me", me3.get("logged_in") is True and me3.get("role") == "viewer" and me3.get("name") == "张三")

r = c.get("/api/auth/sso/callback?code=abc&state=badstate", follow_redirects=False)
check("sso.bad_state", r.status_code == 302 and "sso_error=state_invalid" in r.headers.get("location", ""))


def fail_exchange(code):
    raise RuntimeError("idp down")


session_service.exchange_code = fail_exchange
r = c.get(f"/api/auth/sso/callback?code=abc&state={urllib.parse.quote(session_service.make_state())}", follow_redirects=False)
check("sso.exchange_failed", r.status_code == 302 and "sso_error=exchange_failed" in r.headers.get("location", ""))
session_service.exchange_code = orig_exchange

settings.login_page_enabled = False
check("config.login_page_disabled", c.get("/api/auth/config").json()["login_page_enabled"] is False)

import time
time.sleep(0.2)
with SessionLocal() as db:
    actions = [a.action for a in db.query(AuditLog).all()]
check("audit.auth", {"auth.demo_login", "auth.sso_start", "auth.sso_login", "auth.sso_failed"} <= set(actions), str(set(actions)))

# ---- 后台 SSO 配置（DB 覆盖 env，secret 不回显） ----
c5 = TestClient(app, headers={"X-API-Token": "svc-token"})
r = c5.get("/api/auth/sso-config")
sc = r.json()
check("sso_cfg.get_env", r.status_code == 200 and sc["source"] == "env" and sc["provider"] == "Authing OIDC"
      and sc["client_secret_set"] is True and sc["enabled"] is True and "client_secret" not in sc, str(sc)[:200])
r = c5.put("/api/auth/sso-config", json={"provider": "Corp OIDC", "authorize_url": "https://sso.corp/oidc/auth",
                                         "token_url": "https://sso.corp/oidc/token", "userinfo_url": "https://sso.corp/oidc/me",
                                         "client_id": "corp-cid", "client_secret": "", "scopes": "openid email"})
sc2 = r.json()
check("sso_cfg.put_db", r.status_code == 200 and sc2["source"] == "db" and sc2["provider"] == "Corp OIDC"
      and sc2["client_id"] == "corp-cid" and sc2["client_secret_set"] is True and '"client_secret"' not in r.text, r.text[:200])
cfg3 = c.get("/api/auth/config").json()
check("sso_cfg.affects_config", cfg3["sso_enabled"] is True and cfg3["sso_provider"] == "Corp OIDC")
r = c.get("/api/auth/sso/start", follow_redirects=False)
check("sso_cfg.affects_redirect", r.status_code == 302 and r.headers.get("location", "").startswith("https://sso.corp/oidc/auth?"))
# 改 secret 不回显
r = c5.put("/api/auth/sso-config", json={"client_secret": "new-secret"})
check("sso_cfg.secret_update", r.status_code == 200 and r.json()["client_secret_set"] is True and "new-secret" not in r.text)
# 清空 secret
r = c5.put("/api/auth/sso-config", json={"clear_secret": True})
check("sso_cfg.secret_clear", r.status_code == 200 and r.json()["client_secret_set"] is False)
# DB 显式空串覆盖 env → 关闭 SSO
r = c5.put("/api/auth/sso-config", json={"provider": "SSO", "authorize_url": "", "token_url": "", "userinfo_url": "", "client_id": "", "redirect_uri": "", "scopes": "openid profile email"})
check("sso_cfg.clear_disable", r.status_code == 200 and r.json()["enabled"] is False)
check("sso_cfg.config_disabled", c.get("/api/auth/config").json()["sso_enabled"] is False)
r = c5.put("/api/auth/sso-config", json={"authorize_url": "https://sso2.corp/auth", "token_url": "https://sso2.corp/token",
                                         "userinfo_url": "https://sso2.corp/me", "client_id": "cid2"})
check("sso_cfg.reenable", r.json()["enabled"] is True and r.json()["authorize_url"] == "https://sso2.corp/auth")
# 无 token 时不可读写（AUTH_ENABLED=true）
c6 = TestClient(app)
check("sso_cfg.auth_required", c6.get("/api/auth/sso-config").status_code == 401 and c6.put("/api/auth/sso-config", json={}).status_code == 401)
with SessionLocal() as db:
    actions2 = [a.action for a in db.query(AuditLog).all()]
check("sso_cfg.audit", "settings.sso_config_updated" in actions2)

print(f"\n登录页（SSO + DEMO）全部通过：{len(PASSED)} 项")
