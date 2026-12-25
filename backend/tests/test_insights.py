"""历史趋势 / 安全态势 冒烟测试：python3 tests/test_insights.py"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-insight-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["SECURITY_TLS_TARGETS"] = ""

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.models import CmsMetric  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# ---------- 准备 ----------
r = client.post("/api/assets/seed")
check("seed.assets", r.status_code == 200 and r.json()["total"] == 14, r.text[:200])
client.post("/api/demo/seed")

db = SessionLocal()
before = db.query(CmsMetric).count()
db.close()
client.post("/api/assets/scan/start")
db = SessionLocal()
after = db.query(CmsMetric).count()
db.close()
check("metrics.append_history", after > before, f"{before} -> {after}")

assets = client.get("/api/assets").json()
ecs = [a for a in assets if a["service"] == "ECS"][0]
check("metrics.eav_dedup", "cpu" in ecs["metrics"] and "mem" in ecs["metrics"], str(ecs["metrics"]))

# ---------- 1. 运维趋势 ----------
r = client.get("/api/trends/ops", params={"days": 7})
check("trends.ops", r.status_code == 200, r.text[:200])
t = r.json()
check("trends.days", t["window_days"] == 7 and len(t["daily"]) == 7, str(len(t["daily"])))
dates = [d["date"] for d in t["daily"]]
check("trends.dates_asc", dates == sorted(dates) and len(set(dates)) == 7, str(dates))
check("trends.totals", t["totals"]["incidents"] >= 4 and t["totals"]["alerts"] >= 5, str(t["totals"]))
today = t["daily"][-1]
check("trends.today_bucket", today["incidents"] >= 4 and today["alerts"] >= 5, str(today))
check("trends.fields", all(k in today for k in ("incidents", "alerts", "critical", "warning", "resolved", "mttr_avg_sec", "silenced", "suppressed")))
r = client.get("/api/trends/ops", params={"days": 1000})
check("trends.days_clamped", r.status_code == 200 and len(r.json()["daily"]) == 90, str(len(r.json()["daily"])))

# ---------- 2. 指标趋势 ----------
r = client.get("/api/trends/metrics", params={"asset_id": ecs["id"], "metric": "cpu", "days": 7})
check("metrics.trend", r.status_code == 200 and len(r.json()["points"]) >= 1, r.text[:200])
m = r.json()
check("metrics.available", "cpu" in m["available_metrics"] and "mem" in m["available_metrics"], str(m["available_metrics"]))
check("metrics.no_synthetic_yet", m["has_synthetic"] is False and m["points"][-1]["synthetic"] is False)
check("metrics.404", client.get("/api/trends/metrics", params={"asset_id": "nope", "metric": "cpu"}).status_code == 404)
check("metrics.422", client.get("/api/trends/metrics", params={"asset_id": ecs["id"]}).status_code == 422)

# ---------- 3. 历史回填（演示）----------
r = client.post("/api/assets/seed-history", params={"days": 5})
check("seed_history.ok", r.status_code == 200 and r.json()["inserted"] > 0 and r.json()["assets"] == 14, r.text[:200])
n1 = r.json()["inserted"]
db = SessionLocal()
syn1 = db.query(CmsMetric).filter(CmsMetric.synthetic == True).count()  # noqa: E712
db.close()
check("seed_history.db_rows", syn1 == n1, f"{syn1} vs {n1}")
r = client.post("/api/assets/seed-history", params={"days": 5})
db = SessionLocal()
syn2 = db.query(CmsMetric).filter(CmsMetric.synthetic == True).count()  # noqa: E712
db.close()
check("seed_history.idempotent", syn2 == syn1, f"{syn1} -> {syn2}")

r = client.get("/api/trends/metrics", params={"asset_id": ecs["id"], "metric": "cpu", "days": 7})
m = r.json()
check("metrics.trend_with_history", len(m["points"]) >= 5 and m["has_synthetic"] is True, f"points={len(m['points'])}")
check("metrics.real_latest", any(p["synthetic"] is False for p in m["points"]) and m["points"][-1]["synthetic"] is False,
      str(m["points"][-2:]))

# ---------- 4. 安全态势 ----------
r = client.get("/api/security/posture")
check("security.ok", r.status_code == 200, r.text[:200])
p = r.json()
check("security.score", isinstance(p["score"], int) and 0 <= p["score"] <= 100, str(p["score"]))
ids = {c["id"] for c in p["checks"]}
check("security.checks", {"auth", "cors", "notify", "llm", "remediation", "asset_source"} <= ids, str(ids))
check("security.default_findings", any(c["id"] == "auth" and c["status"] == "warn" for c in p["checks"])
      and any(c["id"] == "asset_source" and c["status"] == "warn" for c in p["checks"])
      and any(c["id"] == "remediation" and c["status"] == "pass" for c in p["checks"]), str([(c["id"], c["status"]) for c in p["checks"]]))
check("security.summary", sum([p["summary"]["pass"], p["summary"]["warn"], p["summary"]["fail"]]) == len(p["checks"]), str(p["summary"]))
check("security.tls_unconfigured", p["tls_configured"] is False and p["tls"] == [])

# 安全类告警识别
client.post("/api/webhook/alertmanager", json={"alerts": [{
    "status": "firing",
    "labels": {"alertname": "SSLCertificateExpiring", "severity": "warning", "service": "gateway",
               "namespace": "edge", "cluster": "edge-k8s"},
    "annotations": {"summary": "certificate expires in 5 days", "description": "tls cert near expiry"},
    "startsAt": "2026-12-23T15:30:00Z", "fingerprint": "sec-1",
}]})
client.post("/api/webhook/alertmanager", json={"alerts": [{
    "status": "firing",
    "labels": {"alertname": "NormalBizAlert", "severity": "warning", "service": "shop",
               "namespace": "prod", "cluster": "prod-k8s"},
    "annotations": {"summary": "cart latency high"}, "startsAt": "2026-12-23T15:30:00Z", "fingerprint": "sec-2",
}]})
p2 = client.get("/api/security/posture").json()
check("security.alerts_detected", p2["security_alerts"]["total"] >= 1
      and any(i["alertname"] == "SSLCertificateExpiring" for i in p2["security_alerts"]["items"]), str(p2["security_alerts"])[:300])
check("security.normal_not_flagged", all(i["alertname"] != "NormalBizAlert" for i in p2["security_alerts"]["items"]))
check("security.incidents_counted", p2["security_alerts"]["incidents"] >= 1, str(p2["security_alerts"]["incidents"]))

# 配置变更触发检查结果变化
settings.auth_enabled = True
settings.api_token = ""
# 读门禁：AUTH 开启后匿名读 401；用 DEMO 会话 token 取 posture
check("security.read_gate_401", client.get("/api/security/posture").status_code == 401)
tok_sec = client.post("/api/auth/demo-login").json()["token"]
p3 = client.get("/api/security/posture", headers={"Authorization": f"Bearer {tok_sec}"}).json()
check("security.auth_fail", any(c["id"] == "auth" and c["status"] == "fail" for c in p3["checks"]), str([(c["id"], c["status"]) for c in p3["checks"]]))
settings.auth_enabled = False
settings.api_token = ""

settings.security_tls_targets = "127.0.0.1:1"
p4 = client.get("/api/security/posture").json()
check("security.tls_fail", p4["tls_configured"] is True and len(p4["tls"]) == 1 and p4["tls"][0]["status"] == "fail", str(p4["tls"]))
settings.security_tls_targets = ""

# ---------- 5. 审计 ----------
actions = [a["action"] for a in client.get("/api/audit?limit=200").json()]
check("audit.seed_history", "assets.seed_history" in actions, str(sorted(set(actions)))[:300])

print("\n========== 历史趋势/安全态势全部通过：%d 项 ==========" % len(PASSED))
