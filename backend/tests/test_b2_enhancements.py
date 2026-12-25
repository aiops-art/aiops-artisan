"""B2 功能增强回归：规则热编辑 API、相似聚类降噪、三类模板报告。"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(prefix="artisan-b2-"), "test.db")
os.environ["AUTH_ENABLED"] = "false"
os.environ["COLLECTOR_DEMO"] = "true"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402
from app.core.db import Base, engine, SessionLocal  # noqa: E402
from app.models import models  # noqa: E402
from app.main import app  # noqa: E402
from app.services import ai_report_service, noise_reducer  # noqa: E402
from app.services.rule_loader import load_rules, RULES_FILE  # noqa: E402

Base.metadata.create_all(bind=engine)
client = TestClient(app)
checks = 0


def ck(cond, msg):
    global checks
    assert cond, f"FAIL {msg}"
    checks += 1


# 1) 规则热编辑 API（备份并恢复真实规则文件）
original = RULES_FILE.read_text(encoding="utf-8") if RULES_FILE.exists() else None
try:
    r = client.get("/api/rules")
    ck(r.status_code == 200 and len(r.json()["files"]) == 2, "GET /api/rules")
    r = client.get("/api/rules/rca")
    ck(r.status_code == 200 and "rules:" in r.json()["text"], "GET /api/rules/rca")
    r = client.put("/api/rules/rca", json={"text": "rules: [}\n"})
    ck(r.status_code == 400, "invalid YAML rejected")
    r = client.put("/api/rules/rca", json={"text": "rules:\n  - id: t\n"})
    ck(r.status_code == 400, "missing required field rejected")
    import yaml
    data = yaml.safe_load(original) or {}
    data.setdefault("rules", []).append({"id": "b2_probe", "root_cause": "测试根因", "confidence": 10})
    candidate = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    r = client.put("/api/rules/rca", json={"text": candidate})
    ck(r.status_code == 200 and r.json()["count"] >= 1, "PUT /api/rules/rca")
    ck(any(x.get("id") == "b2_probe" for x in load_rules(force=True).get("rules", [])), "hot reload applied")
finally:
    if original is None:
        RULES_FILE.unlink(missing_ok=True)
    else:
        RULES_FILE.write_text(original, encoding="utf-8")
    load_rules(force=True)

# 2) 相似聚类降噪
from datetime import datetime  # noqa: E402
with SessionLocal() as db:
    now = datetime.utcnow()
    for i in range(3):
        db.add(models.Alert(
            fingerprint=f"b2-fp-{i}", alertname="HighCPUUsage", service="web",
            labels_json='{"pod":"web-0","cluster":"prod","namespace":"default"}',
            starts_at=now, created_at=now, status="firing",
        ))
    db.add(models.Alert(
        fingerprint="b2-fp-other", alertname="DiskFull", service="db",
        labels_json='{"pod":"db-0","cluster":"prod","namespace":"data"}',
        starts_at=now, created_at=now, status="firing",
    ))
    db.commit()
    c = noise_reducer.cluster_alerts(db, days=1, threshold=0.55)
    ck(c["alerts_scanned"] == 4, f"cluster scanned 4 ({c['alerts_scanned']})")
    ck(c["cluster_count"] >= 1 and c["mergeable_alerts"] >= 2, "near-duplicate alerts clustered")
    fw = noise_reducer.feedback_weights(db, days=7)
    ck(fw["total_feedback"] == 0 and "by_service" in fw, "feedback_weights shape")
r = client.get("/api/analytics/noise")
ck(r.status_code == 200 and "similarity_clusters" in r.json() and "feedback_weights" in r.json(), "analytics/noise extended")

# 3) 三类模板报告
for kind in ("noise_audit", "slo_review", "capacity_outlook"):
    with SessionLocal() as db:
        rep = ai_report_service.run_report(db, kind)
        ck(rep.type == kind and rep.fallback and rep.content_md, f"template report {kind}")
r = client.post("/api/ai/reports", json={"type": "noise_audit", "params": {"days": 7}})
ck(r.status_code in (200, 201), f"POST /api/ai/reports noise_audit -> {r.status_code}")

print(f"B2 功能增强测试全部通过：{checks} 项")
