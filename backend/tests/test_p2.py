"""P2 冒烟测试：安全评分历史 / 数据保留 / 日期下钻 / Webhook 密钥。python3 tests/test_p2.py"""
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-p2-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["SECURITY_TLS_TARGETS"] = ""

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


# ---------- 准备 ----------
client.post("/api/assets/seed")
client.post("/api/demo/seed")

# ---------- 1. 安全评分历史 ----------
p = client.get("/api/security/posture").json()
check("posture.score", isinstance(p["score"], int))
h = client.get("/api/security/history?days=30").json()
check("history.has_point", len(h["points"]) >= 1, str(h))
check("history.score_match", h["points"][-1]["score"] == p["score"], str(h["points"][-1]))
# 1 小时内重复计算合并为一条
n1 = len(h["points"])
client.get("/api/security/posture")
h2 = client.get("/api/security/history?days=30").json()
check("history.dedupe_hour", len(h2["points"]) == n1, f"{n1} -> {len(h2['points'])}")

# ---------- 2. 数据保留 ----------
r = client.get("/api/maintenance/retention?days=90").json()
check("retention.preview", r["days"] == 90 and isinstance(r["counts"], dict) and "audit_logs" in r["counts"], str(r))
r = client.post("/api/maintenance/prune?days=90&dry_run=true").json()
check("retention.dry_run", r["dry_run"] is True and r["deleted"] == {}, str(r))
r = client.post("/api/maintenance/prune?days=365&dry_run=false").json()
check("retention.prune_ok", r["dry_run"] is False and "deleted" in r, str(r))

# ---------- 3. 事件日期过滤 ----------
today = datetime.utcnow().strftime("%Y-%m-%d")
r = client.get("/api/incidents?date=" + today)
check("incidents.date_today", r.status_code == 200 and len(r.json()) >= 1, r.text[:200])
r = client.get("/api/incidents?date=1999-01-01")
check("incidents.date_empty", r.status_code == 200 and r.json() == [], r.text[:200])
r = client.get("/api/incidents?date=not-a-date")
check("incidents.date_bad", r.status_code == 400, r.text[:200])

# ---------- 4. Webhook 共享密钥 ----------
payload = {"alerts": [{"status": "firing", "labels": {"alertname": "P2SecretAlert", "service": "svc-p2"}, "annotations": {}}]}
settings.webhook_secret = "s3cr3t-token"
r = client.post("/api/webhook/alertmanager", json=payload)
check("webhook.secret_missing_401", r.status_code == 401, r.text[:200])
r = client.post("/api/webhook/alertmanager", json=payload, headers={"X-Webhook-Token": "wrong"})
check("webhook.secret_wrong_401", r.status_code == 401, r.text[:200])
r = client.post("/api/webhook/alertmanager", json=payload, headers={"X-Webhook-Token": "s3cr3t-token"})
check("webhook.secret_ok", r.status_code == 200 and r.json()["created_alerts"] == 1, r.text[:200])
settings.webhook_secret = ""
r = client.post("/api/webhook/alertmanager", json=payload)
check("webhook.no_secret_backcompat", r.status_code == 200, r.text[:200])

# ---------- 5. 操作人身份贯穿 ----------
from app.core.config import settings as st  # noqa: E402
st.operator_name = "oncall-alice"
r = client.post("/api/incidents/1/feedback", json={"verdict": "true_positive", "comment": "ok"})
check("operator.feedback_actor", r.status_code == 200 and r.json()["created_by"] == "oncall-alice", r.text[:200])
r = client.post("/api/silences", json={"reason": "op 测试", "duration_minutes": 5})
check("operator.silence_actor", r.status_code == 200 and r.json()["created_by"] == "oncall-alice", r.text[:200])
logs = client.get("/api/audit?limit=5").json()
check("operator.audit_actor", any(a["actor"] == "oncall-alice" for a in logs), str([a["actor"] for a in logs]))
st.operator_name = "user"

# ---------- 6. Webhook 安全基线检查项 ----------
p = client.get("/api/security/posture").json()
check("security.webhook_check_present", any(c["id"] == "webhook" and c["status"] == "warn" for c in p["checks"]), str([(c["id"], c["status"]) for c in p["checks"]]))
settings.webhook_secret = "s"
p2 = client.get("/api/security/posture").json()
check("security.webhook_check_pass", any(c["id"] == "webhook" and c["status"] == "pass" for c in p2["checks"]))
settings.webhook_secret = ""

# ---------- 7. 分页响应头 ----------
for path, key in [("/api/ai/reports?limit=1", "reports"), ("/api/audit?limit=1", "audit"), ("/api/remediation/plans?limit=1", "plans")]:
    r = client.get(path)
    check(f"paging.{key}_header", r.status_code == 200 and "x-total-count" in {k.lower() for k in r.headers.keys()}, str(dict(r.headers))[:200])

print("\n========== P2 全部通过：%d 项 ==========" % len(PASSED))
