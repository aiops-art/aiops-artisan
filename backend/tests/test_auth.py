"""鉴权链路测试：AUTH_ENABLED=true 时读写接口都需 X-API-Token（/api/health 等公开）。python3 tests/test_auth.py"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-auth-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# 开启鉴权
settings.auth_enabled = True
settings.api_token = "tok-test-123"

# 敏感读接口需鉴权；健康检查保持公开
r = client.get("/api/incidents")
check("auth.read_requires_token", r.status_code == 401, r.text[:200])
r = client.get("/api/incidents", headers={"X-API-Token": "tok-test-123"})
check("auth.read_with_token", r.status_code == 200, r.text[:200])
r = client.get("/api/audit")
check("auth.audit_requires_token", r.status_code == 401, r.text[:200])
r = client.get("/api/health")
check("auth.health_open", r.status_code == 200, r.text[:200])

# 写接口：无 token / 错 token 401
payload = {"kind": "silence", "service": "*", "cluster": "*", "reason": "鉴权测试", "duration_minutes": 5}
r = client.post("/api/silences", json=payload)
check("auth.write_no_token_401", r.status_code == 401, r.text[:200])
r = client.post("/api/silences", json=payload, headers={"X-API-Token": "wrong"})
check("auth.write_wrong_token_401", r.status_code == 401, r.text[:200])
r = client.post("/api/silences", json=payload, headers={"X-API-Token": "tok-test-123"})
check("auth.write_with_token_200", r.status_code == 200, r.text[:200])
sid = r.json()["id"]

r = client.post("/api/demo/seed")
check("auth.seed_no_token_401", r.status_code == 401, r.text[:200])
r = client.post("/api/demo/seed", headers={"X-API-Token": "tok-test-123"})
check("auth.seed_with_token_200", r.status_code == 200, r.text[:200])

r = client.post("/api/webhook/alertmanager", json={"alerts": []})
check("auth.webhook_no_token_401", r.status_code == 401, r.text[:200])
r = client.post("/api/webhook/alertmanager", json={"alerts": []}, headers={"X-API-Token": "tok-test-123"})
check("auth.webhook_with_token_200", r.status_code == 200, r.text[:200])

# 删除恢复
r = client.delete(f"/api/silences/{sid}", headers={"X-API-Token": "tok-test-123"})
check("auth.delete_with_token_200", r.status_code == 200, r.text[:200])

# 关闭鉴权后写接口恢复开放
settings.auth_enabled = False
settings.api_token = ""
r = client.post("/api/demo/seed")
check("auth.disabled_open", r.status_code == 200, r.text[:200])

print("\n========== 鉴权链路全部通过：%d 项 ==========" % len(PASSED))
