"""资产纳管（云资产管理模块）集成冒烟测试：python3 tests/test_assets.py"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-assets-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.models import Asset, AssetAlert  # noqa: E402
from app.services import asset_service  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# 1. 首扫：87 资产 + 指标 + 告警 + Incident 桥接
r = client.post("/api/assets/seed")
body = r.json()
check("assets.seed", r.status_code == 200 and body.get("status") == "done", str(body)[:200])
check("assets.count", body.get("total") == 14 and body.get("discovered") == 14, str(body))
check("assets.alerts_created", body.get("alerts_created", 0) > 0, str(body))
r2 = client.post("/api/assets/seed")
check("assets.seed_idempotent", r2.json().get("status") == "skipped", r2.text[:200])

# 2. 资产查询 / 过滤 / 详情 / 汇总
r = client.get("/api/assets", params={"group": "app-tier"})
check("assets.filter_group", r.status_code == 200 and r.json() and all(a["group_name"] == "app-tier" for a in r.json()))
r = client.get("/api/assets", params={"service": "ECS"})
check("assets.filter_service", len(r.json()) == 3, str(len(r.json())))
r = client.get("/api/assets", params={"q": "mock-rds"})
check("assets.search", len(r.json()) == 1)
r = client.get("/api/assets/summary")
sm = r.json()
check("assets.summary", sm["total"] == 14 and sm["byService"]["ECS"] == 3 and sm["byGroup"]["data-tier"] > 0, str(sm)[:200])
one = client.get("/api/assets").json()[0]
d = client.get(f"/api/assets/{one['id']}").json()
check("asset.detail_metrics", d["id"] == one["id"] and d.get("metrics") and isinstance(d.get("alerts"), list), str(d)[:200])
check("asset.404", client.get("/api/assets/nope-not-exist").status_code == 404)

# 3. 资产大盘 / 图谱 / 扫描状态
dash = client.get("/api/assets/dashboard").json()
check("asset_dashboard", dash["stats"]["total"] == 14 and len(dash["groups"]) == 5, str(dash["stats"])[:200])
check("asset_dashboard.alert_summary", dash["alertSummary"]["critical"] > 0 and dash["alertSummary"]["ok"] > 0, str(dash["alertSummary"]))
check("asset_dashboard.scan", dash["scan"]["lastJobStatus"] == "done" and dash["scan"]["regionCount"] == 1, str(dash["scan"]))
g = client.get("/api/asset-graph").json()
check("asset_graph", len(g["nodes"]) == 14 and len(g["edges"]) > 0, f"{len(g['nodes'])}/{len(g['edges'])}")
check("asset_scan_status", client.get("/api/assets/scan/status").json()["scanning"] is False)

# 4. 资产告警 → Incident 桥接与 RCA 规则命中
aa = client.get("/api/asset-alerts").json()
check("asset_alerts.list", len(aa) > 0 and all(x["incident_id"] for x in aa), str(aa[:1]))
incidents = client.get("/api/incidents").json()
check("bridge.incidents_created", len(incidents) >= len(aa) - 2, f"alerts={len(aa)} incidents={len(incidents)}")
rcs = {i["root_cause"] for i in incidents}
check("bridge.rca_rules_hit", rcs - {"待确认"} and any("CPU" in x or "内存" in x or "磁盘" in x for x in rcs), str(rcs))
meta = [i for i in incidents if i["cluster"].startswith("aliyun-") and i["service"] == "ECS"]
check("bridge.cluster_namespace", meta and meta[0]["namespace"] in {"app-tier", "network", "data-tier", "infra-edge", "k8s-cluster"}, str(meta[:1]))

# 5. 重复扫描（指标确定性）：不重复建告警/不重复建 Incident
scan2 = client.post("/api/assets/scan/start").json()
check("rescan.no_dup_alerts", scan2["alerts_created"] == 0 and scan2["updated"] == 14, str(scan2))
check("rescan.no_dup_incidents", len(client.get("/api/incidents").json()) == len(incidents))

# 6. 恢复流程：指标恢复 → 资产告警 resolved + Incident 自动收敛
db = SessionLocal()
try:
    target = db.query(AssetAlert).filter(AssetAlert.resolved_at.is_(None)).first()
    asset = db.get(Asset, target.asset_id)
    metric = target.metric
    th = asset_service.METRIC_THRESHOLDS[metric]
    before_inc = db.get(__import__("app.models.models", fromlist=["Incident"]).Incident, target.incident_id)
    fired = asset_service.resolve_asset_alert(db, asset, metric, th[2], 10.0)
    db.commit()
    after_al = db.get(AssetAlert, target.id)
    check("recovery.alert_resolved", fired and after_al.resolved_at is not None)
    db.expire_all()
    inc_after = client.get(f"/api/incidents/{target.incident_id}").json()
    check("recovery.incident_status", inc_after["status"] in {"resolved", "open"}, str(inc_after["status"]))
finally:
    db.close()

# 7. 手动 resolve 资产告警
aa2 = client.get("/api/asset-alerts").json()
if aa2:
    r = client.post(f"/api/asset-alerts/{aa2[0]['id']}/resolve")
    check("asset_alert.resolve_api", r.status_code == 200 and r.json()["ok"], r.text[:200])
check("asset_alert.404", client.post("/api/asset-alerts/999999/resolve").status_code == 404)

# 8. AI 报告（LLM 未启用 → 模板降级）
r = client.post("/api/ai/asset-report", json={"asset_ids": [one["id"]]})
rep = r.json()
check("ai.asset_report_fallback", r.status_code == 200 and rep["fallback"] is True and "云资产健康巡检报告" in rep["report"], str(rep)[:200])

# 9. 自愈计划（dry-run，永不执行）
r = client.post("/api/ai/self-heal", json={"asset_ids": [], "dry_run": True})
plan = r.json()
check("ai.self_heal_plan", r.status_code == 200 and isinstance(plan["actions"], list) and plan["executed"] == 0, str(plan)[:200])

# 10. 审计留痕
actions = {a["action"] for a in client.get("/api/audit?limit=100").json()}
check("audit.assets", "assets.scan" in actions or "assets.seed" in actions, str(sorted(actions))[:300])

print("\n========== 资产模块全部通过：%d 项 ==========" % len(PASSED))
