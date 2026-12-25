"""改进批次测试：自愈预检 / Webhook HMAC 防重放 / 复盘沉淀+相似事件 / 误报反馈回流。python3 tests/test_improvements.py"""
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-imp-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["REMEDIATION_MODE"] = "advice"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.models import Evidence, RemediationAction, Runbook  # noqa: E402
from app.services import executor_service, precheck_service  # noqa: E402
from app.api.webhook_routes import sign_webhook_body  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# ============================================================
# 1. 自愈预检真正执行
# ============================================================
def fake_probe(url, timeout=3.0):
    return ("ok" in url), (f"GET {url} -> 200" if "ok" in url else f"GET {url} 失败: ConnectError")


precheck_service.probe_http = fake_probe

r = client.post("/api/webhooks/generic", json={"alertname": "HighMemoryUsage", "severity": "critical", "service": "pre-svc",
                                               "cluster": "prod-k8s", "summary": "内存 96% OOM 风险"})
inc = r.json()["new_incidents"][0]
r = client.post("/api/remediation/plans", json={"incident_id": inc})
plan = r.json()
pid = plan["id"]
aid0 = plan["actions"][0]["id"]
aid1 = plan["actions"][1]["id"]


def set_precheck_urls(plan_id, urls_by_action):
    db = SessionLocal()
    try:
        for aid, urls in urls_by_action.items():
            a = db.get(RemediationAction, aid)
            a.params = {**(a.params or {}), "precheck_urls": urls}
        db.commit()
    finally:
        db.close()


set_precheck_urls(pid, {aid0: ["http://bad.local/health"], aid1: ["http://ok.local/health"]})
r = client.post(f"/api/remediation/plans/{pid}/precheck")
res = r.json()["precheck"]
check("pre.run_endpoint", r.status_code == 200 and len(res) == len(plan["actions"]), str(res)[:300])
check("pre.fail_detected", res[str(aid0)]["status"] == "fail" and res[str(aid1)]["status"] == "pass", str(res)[:300])
detail = client.get(f"/api/remediation/plans/{pid}").json()
check("pre.stored_in_plan", str(aid0) in (detail["result"] or {}).get("precheck", {}))
# 真实 probe_http（无服务端口）应失败
ok_real, det_real = precheck_service.__dict__["probe_http"] if False else (None, None)
orig = None
import importlib  # noqa: E402
precheck_real = importlib.reload(precheck_service)  # 恢复真实实现用于单点验证
ok2, det2 = precheck_real.probe_http("http://127.0.0.1:9/", timeout=0.5)
check("pre.real_probe_fail", ok2 is False and "失败" in det2, det2)
precheck_service.probe_http = fake_probe  # 重新打桩

# Gate：审批投递时 fail 动作被拦截转人工，只投递通过预检的动作
dispatches = []


def fake_dispatch(plan_id, payload):
    dispatches.append(payload)
    return {"sent": True, "status_code": 200, "response": "ok"}


executor_service.dispatch_execution = fake_dispatch
settings.remediation_mode = "executable"
settings.remediation_executor_url = "http://executor.local/run"
r = client.post("/api/webhooks/generic", json={"alertname": "HighMemoryUsage", "severity": "critical", "service": "pre-svc-2",
                                               "cluster": "prod-k8s", "summary": "内存 96% OOM 风险"})
inc2 = r.json()["new_incidents"][0]
plan2 = client.post("/api/remediation/plans", json={"incident_id": inc2}).json()
pid2 = plan2["id"]
a0 = plan2["actions"][0]["id"]
a1 = plan2["actions"][1]["id"]
set_precheck_urls(pid2, {a0: ["http://bad.local/health"]})
r = client.post(f"/api/remediation/plans/{pid2}/approve", json={"approved_by": "alice", "comment": ""})
plan2 = r.json()
check("pre.gate_dispatch_passed_only", len(dispatches) == 1 and [a["id"] for a in dispatches[0]["actions"]] == [a1],
      str([a["id"] for a in dispatches[0]["actions"]]) if dispatches else "no dispatch")
det2 = client.get(f"/api/remediation/plans/{pid2}").json()
blocked = next(a for a in det2["actions"] if a["id"] == a0)
check("pre.gate_blocked_manual", blocked["status"] == "manual_required" and "预检未通过" in blocked["output"], str(blocked)[:300])
check("pre.gate_recorded", det2["result"].get("precheck_blocked") == [a0] and det2["result"]["precheck"][str(a0)]["status"] == "fail")

# 全部动作被拦截 → 不投递
r = client.post("/api/webhooks/generic", json={"alertname": "HighCPU", "severity": "warning", "service": "pre-svc-3",
                                               "cluster": "prod-k8s", "summary": "CPU 95%"})
inc3 = r.json()["new_incidents"][0]
plan3 = client.post("/api/remediation/plans", json={"incident_id": inc3}).json()
pid3 = plan3["id"]
set_precheck_urls(pid3, {a["id"]: ["http://bad.local/health"] for a in plan3["actions"]})
before = len(dispatches)
client.post(f"/api/remediation/plans/{pid3}/approve", json={"approved_by": "alice", "comment": ""})
check("pre.gate_all_blocked_no_dispatch", len(dispatches) == before)
settings.remediation_executor_url = ""
settings.remediation_mode = "advice"

# ============================================================
# 2. 入站 Webhook HMAC 签名 + 时间窗防重放
# ============================================================
settings.webhook_signing_secret = "hook-sign-secret"
body_obj = {"alertname": "HmacTestAlert", "severity": "warning", "service": "hmac-svc", "cluster": "prod-k8s", "status": "firing"}
raw = json.dumps(body_obj).encode()
ts = str(int(time.time()))
sig = sign_webhook_body("hook-sign-secret", ts, raw)
headers = {"Content-Type": "application/json", "X-Timestamp": ts, "X-Signature": sig}
r = client.post("/api/webhooks/generic", content=raw, headers=headers)
check("hmac.valid_200", r.status_code == 200 and r.json()["created_alerts"] == 1, r.text[:200])
r = client.post("/api/webhooks/generic", content=raw, headers=headers)
check("hmac.replay_409", r.status_code == 409, r.text[:200])
ts2 = str(int(time.time()))
r = client.post("/api/webhooks/generic", content=raw, headers={"Content-Type": "application/json", "X-Timestamp": ts2, "X-Signature": "deadbeef"})
check("hmac.wrong_sig_401", r.status_code == 401, r.text[:200])
r = client.post("/api/webhooks/generic", content=raw, headers={"Content-Type": "application/json"})
check("hmac.missing_headers_401", r.status_code == 401, r.text[:200])
ts3 = str(int(time.time()) - 10000)
sig3 = sign_webhook_body("hook-sign-secret", ts3, raw)
r = client.post("/api/webhooks/generic", content=raw, headers={"Content-Type": "application/json", "X-Timestamp": ts3, "X-Signature": sig3})
check("hmac.expired_ts_401", r.status_code == 401 and "tolerance" in r.text, r.text[:200])
# sha256= 前缀兼容 + alertmanager 原入口同样校验
raw2 = json.dumps({"alerts": [{"status": "firing", "labels": {"alertname": "HmacAM", "service": "am-svc", "cluster": "c"}}]}).encode()
ts4 = str(int(time.time()))
sig4 = "sha256=" + sign_webhook_body("hook-sign-secret", ts4, raw2)
r = client.post("/api/webhook/alertmanager", content=raw2, headers={"Content-Type": "application/json", "X-Timestamp": ts4, "X-Signature": sig4})
check("hmac.alertmanager_signed_200", r.status_code == 200 and r.json()["created_alerts"] == 1, r.text[:200])
raw3 = json.dumps({"alerts": [{"status": "firing", "labels": {"alertname": "HmacAM2", "service": "am-svc", "cluster": "c"}}]}).encode()
r = client.post("/api/webhook/alertmanager", content=raw3, headers={"Content-Type": "application/json"})
check("hmac.alertmanager_missing_401", r.status_code == 401, r.text[:200])
settings.webhook_signing_secret = ""
# 未配签名时 legacy X-Webhook-Token 仍生效
settings.webhook_secret = "legacy-token"
r = client.post("/api/webhooks/generic", json=body_obj)
check("hmac.legacy_token_required_401", r.status_code == 401, r.text[:200])
r = client.post("/api/webhooks/generic", json=body_obj, headers={"X-Webhook-Token": "legacy-token"})
check("hmac.legacy_token_ok", r.status_code == 200, r.text[:200])
settings.webhook_secret = ""

# ============================================================
# 3. 复盘自动沉淀 + 相似历史事件
# ============================================================
r = client.post("/api/webhooks/generic", json={"alertname": "HighMemoryUsage", "severity": "critical", "service": "pm-svc",
                                               "cluster": "prod-k8s", "summary": "内存 96% OOM 风险"})
pm1 = r.json()["new_incidents"][0]
r = client.post(f"/api/incidents/{pm1}/resolve")
check("pm.resolve_ok", r.status_code == 200, r.text[:200])
d1 = client.get(f"/api/incidents/{pm1}").json()
check("pm.evidence_added", any(e["source"] == "postmortem" for e in d1["evidences"]), str([e["source"] for e in d1["evidences"]]))
rbs = client.get("/api/runbooks").json()
check("pm.runbook_draft_created", any(rb["name"].startswith("[自动复盘] pm-svc") and "## 症状" in rb["steps_md"] for rb in rbs),
      str([rb["name"] for rb in rbs])[:200])
# 重复解决幂等：不重复生成 runbook
client.post(f"/api/incidents/{pm1}/resolve")
rbs2 = client.get("/api/runbooks").json()
check("pm.idempotent_runbook", len(rbs2) == len(rbs))

# 第二个同类事件（冷却期外：关闭 reopen cooldown）resolve 后，similar 能查到第一个
settings.incident_reopen_cooldown_minutes = 0
r = client.post("/api/webhooks/generic", json={"alertname": "HighMemoryUsage", "severity": "critical", "service": "pm-svc",
                                               "cluster": "prod-k8s", "summary": "内存 97% OOM 风险"})
pm2 = r.json()["new_incidents"][0]
client.post(f"/api/incidents/{pm2}/resolve")
sim = client.get(f"/api/incidents/{pm2}/similar?limit=5").json()
ids = [s["id"] for s in sim["similar"]]
check("pm.similar_found", pm1 in ids and any(s["score"] >= 3 for s in sim["similar"]), str(sim)[:300])
# 相似事件也有历史对比不重复沉淀同一 runbook 名
rbs3 = client.get("/api/runbooks").json()
check("pm.runbook_dedup_same_name", sum(1 for rb in rbs3 if rb["name"].startswith("[自动复盘] pm-svc")) == 1, str([rb["name"] for rb in rbs3]))

# 自动恢复路径（webhook resolved）也触发沉淀
r = client.post("/api/webhooks/generic", json={"alertname": "DiskAlert", "severity": "warning", "service": "auto-res-svc",
                                               "cluster": "prod-k8s", "status": "firing", "summary": "disk 90%"})
ar_inc = r.json()["new_incidents"][0]
r = client.post("/api/webhooks/generic", json={"alertname": "DiskAlert", "severity": "warning", "service": "auto-res-svc",
                                               "cluster": "prod-k8s", "status": "resolved"})
check("pm.auto_resolved", r.json()["resolved_alerts"] == 1 and client.get(f"/api/incidents/{ar_inc}").json()["status"] == "resolved")
d_ar = client.get(f"/api/incidents/{ar_inc}").json()
check("pm.auto_resolve_postmortem", any(e["source"] == "postmortem" for e in d_ar["evidences"]), str([e["source"] for e in d_ar["evidences"]]))

# ============================================================
# 4. 误报反馈回流（调优建议 + 一键采纳）
# ============================================================
tune_ids = []
for i, tcluster in enumerate(["tune-c1", "tune-c2"]):
    r = client.post("/api/webhooks/generic", json={"alertname": "NoiseAlert", "severity": "warning", "service": "tune-svc",
                                                   "cluster": tcluster, "summary": f"noise {i}"})
    tid = r.json()["new_incidents"][0]
    tune_ids.append(tid)
    r = client.post(f"/api/incidents/{tid}/feedback", json={"verdict": "false_positive", "reason": "noise"})
    assert r.status_code == 200, r.text
r = client.get("/api/analytics/tuning-suggestions?days=30")
sug = r.json()
check("tune.suggestion_created", r.status_code == 200 and any(
    s["type"] == "silence_draft" and s["payload"]["service"] == "tune-svc" and s["payload"]["alertname"] == "NoiseAlert"
    for s in sug["suggestions"]), str(sug)[:400])
check("tune.totals", sug["totals"]["false_positive"] >= 2, str(sug["totals"]))
draft = next(s for s in sug["suggestions"] if s["type"] == "silence_draft" and s["payload"]["service"] == "tune-svc")
r = client.post("/api/analytics/tuning/apply", json=draft["payload"])
check("tune.apply_ok", r.status_code == 200 and r.json().get("silence_id", 0) > 0, r.text[:200])
sls = client.get("/api/silences").json()
check("tune.silence_active", any(s["service"] == "tune-svc" and s["alertname"] == "NoiseAlert" for s in sls), str(sls)[:300])

print("\n========== 改进批次全部通过：%d 项 ==========" % len(PASSED))
