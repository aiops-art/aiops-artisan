"""告警治理（静默/维护窗口/抑制/误报反馈/噪声分析）测试：python3 tests/test_governance.py"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-gov-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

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


def alert(fp, service="svc-a", alertname="WeirdAlert", severity="warning",
          cluster="prod-k8s", ns="prod", starts=None):
    return {
        "status": "firing",
        "labels": {"alertname": alertname, "severity": severity, "service": service,
                   "namespace": ns, "cluster": cluster},
        "annotations": {"summary": f"{alertname} on {service}", "description": "gov test"},
        "startsAt": starts or ago(1),
        "fingerprint": fp,
    }


# ---------- 1. 静默创建 / 匹配 / 命中有记录但不阻断入库 ----------
now = datetime.utcnow()
r = client.post("/api/silences", json={
    "kind": "silence", "service": "svc-silenced", "cluster": "*", "alertname": "*",
    "severity": "*", "reason": "演练窗口", "duration_minutes": 30,
})
check("silence.create", r.status_code == 200 and r.json()["id"] > 0, r.text[:200])
sid = r.json()["id"]
check("silence.list_active", any(s["id"] == sid for s in client.get("/api/silences").json()))

r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-sil", service="svc-silenced")]})
res = r.json()
check("silence.ingested_not_blocked", res["created_alerts"] == 1 and res["silenced_alerts"] == 1, str(res))
inc_id = res["incident_ids"][0]
d = client.get(f"/api/incidents/{inc_id}").json()
check("silence.incident_flag", d["silenced"] is True, str(d["silenced"]))
check("silence.evidence", any(e["type"] == "silence" and "演练窗口" in e["content"] for e in d["evidences"]), str(d["evidences"]))

# 不匹配的 service 不受影响
r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-nosil", service="svc-other")]})
check("silence.no_match", r.json()["silenced_alerts"] == 0 and r.json()["created_alerts"] == 1, str(r.json()))

# ---------- 2. 维护窗口（全通配） ----------
r = client.post("/api/silences", json={
    "kind": "maintenance", "service": "*", "cluster": "*", "reason": "机房割接", "duration_minutes": 15,
})
check("maintenance.create", r.status_code == 200 and r.json()["kind"] == "maintenance")
mw_id = r.json()["id"]
r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-mw", service="svc-mw", cluster="other-cluster")]})
check("maintenance.all_silenced", r.json()["silenced_alerts"] == 1, str(r.json()))
d_mw = client.get(f"/api/incidents/{r.json()['incident_ids'][0]}").json()
check("maintenance.incident_flag", d_mw["silenced"] is True)
client.delete(f"/api/silences/{mw_id}")

# ---------- 3. 过期静默不生效 + 删除 ----------
r = client.post("/api/silences", json={
    "service": "svc-expired", "reason": "过期规则",
    "starts_at": (now - timedelta(minutes=120)).isoformat() + "Z",
    "ends_at": (now - timedelta(minutes=60)).isoformat() + "Z",
})
check("silence.create_expired", r.status_code == 200)
exp_id = r.json()["id"]
check("silence.expired_not_active", all(s["id"] != exp_id for s in client.get("/api/silences").json()))
r = client.post("/api/webhook/alertmanager", json={"alerts": [alert("fp-exp", service="svc-expired")]})
check("silence.expired_no_effect", r.json()["silenced_alerts"] == 0, str(r.json()))
check("silence.delete", client.delete(f"/api/silences/{exp_id}").json()["ok"] is True)
check("silence.delete_404", client.delete("/api/silences/999999").status_code == 404)
check("silence.invalid_kind", client.post("/api/silences", json={"kind": "bad", "duration_minutes": 5}).status_code == 400)
check("silence.invalid_window", client.post("/api/silences", json={
    "starts_at": now.isoformat() + "Z", "ends_at": (now - timedelta(minutes=5)).isoformat() + "Z"}).status_code == 400)

# 清理第一个静默，避免影响后面的抑制测试
client.delete(f"/api/silences/{sid}")

# ---------- 4. 抑制规则：NodeNotReady 抑制同集群 Pod 级告警 ----------
r = client.post("/api/webhook/alertmanager", json={
    "alerts": [alert("fp-node", alertname="NodeNotReady", service="node", severity="critical",
                     cluster="inhib-cluster", ns="kube-system")]})
node_inc = r.json()["incident_ids"][0]
before = len(client.get("/api/incidents").json())
r = client.post("/api/webhook/alertmanager", json={
    "alerts": [alert("fp-pod-inhib", alertname="PodCrashLoopBackOff", service="svc-pod",
                     cluster="inhib-cluster", ns="prod")]})
body = r.json()
after = len(client.get("/api/incidents").json())
check("inhibit.suppressed_count", body["suppressed_alerts"] == 1 and body["created_alerts"] == 0, str(body))
check("inhibit.no_new_incident", after == before, f"{before}->{after}")
d_node = client.get(f"/api/incidents/{node_inc}").json()
check("inhibit.evidence_on_source", any(e["type"] == "suppressed" and "node_down_suppresses_pods" in e["content"] for e in d_node["evidences"]),
      str([e["content"] for e in d_node["evidences"]])[:300])
# 其他集群不受该抑制规则影响
r = client.post("/api/webhook/alertmanager", json={
    "alerts": [alert("fp-pod-other", alertname="PodCrashLoopBackOff", service="svc-pod2",
                     cluster="other-cluster", ns="prod")]})
check("inhibit.cluster_scoped", r.json()["created_alerts"] == 1 and r.json()["suppressed_alerts"] == 0, str(r.json()))

# ---------- 5. 告警质量反馈（新增 / 覆盖） ----------
r = client.post(f"/api/incidents/{inc_id}/feedback", json={
    "verdict": "false_positive", "reason": "noise", "comment": "演练期间误报"})
check("feedback.create", r.status_code == 200 and r.json()["verdict"] == "false_positive", r.text[:200])
check("feedback.get", client.get(f"/api/incidents/{inc_id}/feedback").json()["reason"] == "noise")
r = client.post(f"/api/incidents/{inc_id}/feedback", json={"verdict": "true_positive", "reason": ""})
check("feedback.upsert", r.status_code == 200 and r.json()["verdict"] == "true_positive")
# 再标为误报（用于统计）
client.post(f"/api/incidents/{inc_id}/feedback", json={"verdict": "false_positive", "reason": "noise"})
check("feedback.invalid_verdict", client.post(f"/api/incidents/{inc_id}/feedback", json={"verdict": "x"}).status_code == 400)
check("feedback.404", client.post("/api/incidents/999999/feedback", json={"verdict": "true_positive"}).status_code == 404)
other_inc = client.get("/api/incidents").json()[0]["id"]
if other_inc == inc_id:
    other_inc = client.get("/api/incidents").json()[1]["id"]
client.post(f"/api/incidents/{other_inc}/feedback", json={"verdict": "true_positive"})

# ---------- 6. 噪声分析 ----------
a = client.get("/api/analytics/noise").json()
check("analytics.alerts_total", a["alerts_total"] >= 5, str(a["alerts_total"]))
check("analytics.silenced_count", a["silenced_alerts"] >= 1, str(a["silenced_alerts"]))
check("analytics.suppressed_count", a["suppressed_alerts"] >= 1, str(a["suppressed_alerts"]))
check("analytics.top_alertnames", len(a["top_alertnames"]) >= 2 and a["top_alertnames"][0]["total"] >= 1, str(a["top_alertnames"]))
check("analytics.top_services", len(a["top_services"]) >= 1)
check("analytics.rule_hits", len(a["rule_hits"]) >= 1, str(a["rule_hits"]))
check("analytics.feedback", a["feedback"]["total"] == 2 and a["feedback"]["false_positive"] == 1
      and a["feedback"]["false_positive_rate"] == 50.0, str(a["feedback"]))
check("analytics.fp_reasons", a["feedback"]["false_positive_reasons"] and a["feedback"]["false_positive_reasons"][0]["reason"] == "noise")

# ---------- 7. 审计 ----------
actions = {x["action"] for x in client.get("/api/audit?limit=200").json()}
check("audit.governance", {"silence.create", "silence.delete", "incident.feedback"} <= actions, str(sorted(actions))[:300])

print("\n========== 告警治理全部通过：%d 项 ==========" % len(PASSED))
