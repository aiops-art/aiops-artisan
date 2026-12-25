"""PostgreSQL 集成回归：验证真实 PG15 下的 Alembic 建表、JSON/Boolean/DateTime、序列、命名参数迁移与核心 API。

用法：
  PG_TEST_URL=postgresql+psycopg://artisan:<pwd>@127.0.0.1:5432/aiops_artisan_pgtest \
    backend/.venv/bin/python backend/tests/test_pg_integration.py

测试库需预先创建且可清空（脚本会清空 public schema 下所有表后重跑 Alembic 迁移），绝不使用生产库。
"""
import json
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

url = os.environ.get("PG_TEST_URL", "")
if not url.startswith("postgresql+psycopg://"):
    print("SKIP  PG_TEST_URL 未配置或非 psycopg")
    sys.exit(0)
if "aiops_artisan_pgtest" not in url:
    print("FAIL  拒绝在非 aiops_artisan_pgtest 库上运行破坏性集成测试")
    sys.exit(1)

os.environ["DATABASE_URL"] = url
os.environ["AUTH_ENABLED"] = "false"
os.environ["COLLECTOR_DEMO"] = "true"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["WEBHOOK_SECRET"] = ""
os.environ["WEBHOOK_SIGNING_SECRET"] = ""
os.environ["CHANGE_WINDOW_ENFORCE"] = "false"

from sqlalchemy import inspect, text  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from app.core.db import engine, SessionLocal  # noqa: E402
from app.models import models  # noqa: E402
from app.main import app, _strip_title_prefixes  # noqa: E402
from app.core.migrate import upgrade_head  # noqa: E402

checks = 0


def ck(cond, msg):
    global checks
    assert cond, f"FAIL {msg}"
    checks += 1


with engine.begin() as conn:
    names = [r[0] for r in conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname='public'")).fetchall()]
    for name in names:
        conn.execute(text('DROP TABLE IF EXISTS "' + name + '" CASCADE'))
upgrade_head()
tables = set(inspect(engine).get_table_names())
ck(len(tables) == 30, f"29 tables + alembic_version (got {len(tables)})")
ck("incidents" in tables and "assets" in tables and "cms_metrics" in tables, "core tables present")
ck("alembic_version" in tables, "alembic_version present")

with SessionLocal() as db:
    a = models.Asset(
        id="pg-asset-1", name="pg-web-01", service="web", region="cn-hangzhou",
        group_name="app-tier", meta={"env": "pgtest", "tags": ["a", "b"], "nested": {"x": 1}},
        is_manual=True, confidence=0.95,
    )
    db.add(a)
    inc = models.Incident(
        title="[CRITICAL] pg 集成测试事件", severity="critical", status="open",
        service="web", silenced=False, summary="中文摘要",
    )
    db.add(inc)
    db.flush()
    iid = inc.id
    db.add(models.Alert(
        fingerprint="pg-fp-1", alertname="PGHighCPU", service="web",
        incident_id=iid, labels_json=json.dumps({"cluster": "pgtest", "env": "中文"}, ensure_ascii=False),
        silenced=True, suppressed=False,
    ))
    db.add(models.CmsMetric(asset_id="pg-asset-1", metric_name="cpu", value=91.5, synthetic=True))
    db.commit()

with SessionLocal() as db:
    a = db.get(models.Asset, "pg-asset-1")
    ck(a.meta == {"env": "pgtest", "tags": ["a", "b"], "nested": {"x": 1}}, "JSON roundtrip")
    ck(a.is_manual is True and abs(a.confidence - 0.95) < 1e-6, "Boolean/Float roundtrip")
    ck(a.discovered_at is not None, "DateTime default")
    al = db.query(models.Alert).filter_by(fingerprint="pg-fp-1").first()
    ck(al.silenced is True and al.suppressed is False, "Alert Boolean roundtrip")
    ck("中文" in al.labels_json, "Text/unicode roundtrip")
    cm = db.query(models.CmsMetric).first()
    ck(cm.synthetic is True and abs(cm.value - 91.5) < 1e-6, "CmsMetric roundtrip")

_strip_title_prefixes()
with SessionLocal() as db:
    inc = db.get(models.Incident, iid)
    ck(inc.title == "pg 集成测试事件", f"strip title prefixes on PG ({inc.title})")

with engine.connect() as conn:
    seq = conn.execute(text("SELECT last_value FROM incidents_id_seq")).scalar()
    ck(seq >= iid, f"incidents_id_seq aligned ({seq} >= {iid})")

client = TestClient(app)

for path in (
    "/api/health", "/api/dashboard", "/api/incidents", "/api/alerts", "/api/changes",
    "/api/analytics/noise", "/api/analytics/traffic", "/api/runbooks", "/api/ai/reports",
    "/api/silences", "/api/settings/public", "/api/assets/dashboard",
    "/api/trends/ops", "/api/security/posture", "/api/remediation/plans", "/api/ops/runs",
):
    r = client.get(path)
    ck(r.status_code == 200, f"GET {path} -> {r.status_code}")

payload = {
    "status": "firing", "alerts": [{
        "status": "firing", "labels": {"alertname": "PGWebhookCPU", "service": "web", "severity": "critical"},
        "annotations": {"summary": "pg webhook 测试"}, "startsAt": "2026-12-24T00:00:00Z",
    }],
}
r = client.post("/api/webhook/alertmanager", json=payload)
ck(r.status_code in (200, 202), f"POST webhook -> {r.status_code} {r.text[:120]}")
with SessionLocal() as db:
    hit = db.query(models.Alert).filter_by(alertname="PGWebhookCPU").first()
    ck(hit is not None, "webhook alert persisted in PG")

r = client.post("/api/incidents/1/ack")
ck(r.status_code == 200, f"POST ack -> {r.status_code}")
r = client.post("/api/runbooks", json={
    "name": "PG 集成 Runbook", "service": "web", "symptom": "CPU 高", "steps_md": "1. 查指标",
})
ck(r.status_code == 200, f"POST runbook -> {r.status_code}")
r = client.post("/api/changes", json={
    "title": "PG 变更测试", "service": "web", "env": "pgtest", "change_type": "deploy", "operator": "pgtest",
})
ck(r.status_code == 200, f"POST change -> {r.status_code}")

print(f"PG 集成测试全部通过：{checks} 项")
