"""变更关联（Change Correlation）冒烟测试：python3 tests/test_changes.py"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-changes-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["CHANGE_CORRELATION_MINUTES"] = "60"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services.rule_loader import evaluate_rules  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


def ago(minutes: int) -> str:
    return (datetime.utcnow() - timedelta(minutes=minutes)).isoformat() + "Z"


def alert(fp, service="svc-chg", alertname="WeirdAlert", severity="warning", cluster="prod-k8s",
          ns="prod", starts=None):
    return {
        "status": "firing",
        "labels": {"alertname": alertname, "severity": severity, "service": service,
                   "namespace": ns, "cluster": cluster},
        "annotations": {"summary": f"{alertname} on {service}", "description": "changes smoke"},
        "startsAt": starts or ago(2),
        "fingerprint": fp,
    }


# ---------- 1. 变更登记 / 查询 ----------
r = client.post("/api/changes", json={
    "source": "jenkins", "service": "svc-chg", "cluster": "prod-k8s", "env": "prod",
    "version": "v2.3.1", "operator": "alice", "summary": "svc-chg 发布 v2.3.1",
    "url": "https://ci.example.com/job/svc-chg/12",
    "occurred_at": ago(15),
})
check("change.create", r.status_code == 200 and r.json()["version"] == "v2.3.1", r.text[:200])
change_id = r.json()["id"]
check("change.list_all", len(client.get("/api/changes").json()) == 1)
check("change.filter_service", len(client.get("/api/changes", params={"service": "svc-chg"}).json()) == 1)
check("change.filter_other", len(client.get("/api/changes", params={"service": "nope"}).json()) == 0)
check("change.filter_minutes", len(client.get("/api/changes", params={"minutes": 5}).json()) == 0)

# ---------- 2. 无变更对照：未知告警 → 待确认 ----------
r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-noc", service="svc-plain")]})
inc_plain = r.json()["incident_ids"][0]
d_plain = client.get(f"/api/incidents/{inc_plain}").json()
check("nochange.fallback", d_plain["root_cause"] == "待确认", str(d_plain["root_cause"]))
check("nochange.no_change_evidence", all(e["type"] != "change" for e in d_plain["evidences"]))

# ---------- 3. 有变更：命中规则 + 证据 + 建议 + 置信度加权 ----------
r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-chg", service="svc-chg")]})
body = r.json()
inc_chg = body["incident_ids"][0]
d = client.get(f"/api/incidents/{inc_chg}").json()
check("corr.root_cause", d["root_cause"] == "疑似变更引入", str(d["root_cause"]))
check("corr.change_evidence", any(e["type"] == "change" and "变更 #" in e["content"] for e in d["evidences"]), str(d["evidences"]))
check("corr.suggestion_hint", "[近期变更]" in d["suggestion"] and "v2.3.1" in d["suggestion"], d["suggestion"][:200])
# 70(规则) + 1(告警数加权) + 8(变更加权) = 79
check("corr.confidence_boost", d["confidence"] >= 79, str(d["confidence"]))

# ---------- 4. 事件关联变更接口 ----------
r = client.get(f"/api/incidents/{inc_chg}/changes")
jc = r.json()
check("incident_changes.list", r.status_code == 200 and jc["count"] == 1 and jc["changes"][0]["id"] == change_id, str(jc)[:200])
check("incident_changes.minutes_before", isinstance(jc["changes"][0]["minutes_before"], int), str(jc["changes"][0]))
check("incident_changes.window_param", client.get(f"/api/incidents/{inc_chg}/changes", params={"window": 5}).json()["count"] == 0)
check("incident_changes.404", client.get("/api/incidents/999999/changes").status_code == 404)

# ---------- 5. 超窗变更不关联 ----------
r = client.post("/api/changes", json={
    "source": "gitlab", "service": "svc-old", "cluster": "prod-k8s",
    "version": "v0.9.0", "occurred_at": ago(240),
})
check("change.create_old", r.status_code == 200)
r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-old", service="svc-old")]})
inc_old = r.json()["incident_ids"][0]
d_old = client.get(f"/api/incidents/{inc_old}").json()
check("corr.outside_window", d_old["root_cause"] == "待确认", str(d_old["root_cause"]))
check("incident_changes.old_none", client.get(f"/api/incidents/{inc_old}/changes").json()["count"] == 0)

# ---------- 6. 通配变更（service="*"）命中 ----------
r = client.post("/api/changes", json={
    "source": "manual", "service": "*", "cluster": "*", "version": "infra-1",
    "summary": "全局网络 ACL 调整", "occurred_at": ago(5),
})
check("change.create_wildcard", r.status_code == 200)
r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-wild", service="svc-any")]})
inc_wild = r.json()["incident_ids"][0]
d_wild = client.get(f"/api/incidents/{inc_wild}").json()
check("corr.wildcard", d_wild["root_cause"] == "疑似变更引入", str(d_wild["root_cause"]))

# ---------- 7. 规则引擎条件 change_recent 单测 ----------
rc_true = evaluate_rules({"alertname": "x", "text": "x", "change_recent": "true", "alert_count": 1})
check("rule.change_recent_hit", rc_true[0] == "疑似变更引入", str(rc_true))
rc_false = evaluate_rules({"alertname": "x", "text": "x", "change_recent": "false", "alert_count": 1})
check("rule.change_recent_miss", rc_false[0] == "待确认", str(rc_false))

# ---------- 8. Demo seed 自带演示变更并自动关联 ----------
r = client.post("/api/demo/seed")
seed = r.json()
check("seed.ok", r.status_code == 200 and seed["created_alerts"] == 5, str(seed)[:200])
incs = client.get("/api/incidents").json()
checkout = [i for i in incs if i["service"] == "checkout-api" and i["cluster"] == "prod-k8s"]
check("seed.checkout_incident", len(checkout) == 1, str([i["id"] for i in checkout]))
dco = client.get(f"/api/incidents/{checkout[0]['id']}").json()
check("seed.change_correlated", any(e["type"] == "change" and "v1.4.2" in e["content"] for e in dco["evidences"]), str(dco["evidences"])[:300])
check("seed.checkout_changes_api", client.get(f"/api/incidents/{checkout[0]['id']}/changes").json()["count"] >= 1)

# ---------- 9. 审计留痕 ----------
actions = {a["action"] for a in client.get("/api/audit?limit=200").json()}
check("audit.change_create", "change.create" in actions, str(sorted(actions))[:300])

print("\n========== 变更关联全部通过：%d 项 ==========" % len(PASSED))
