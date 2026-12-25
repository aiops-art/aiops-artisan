"""P3 测试：Zabbix 拉模式轮询 / Zabbix 证据采集 / 自愈 M3 外部执行通道 + 回调验签。python3 tests/test_p3.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-p3-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["ZABBIX_API_URL"] = ""
os.environ["REMEDIATION_MODE"] = "advice"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import executor_service, zabbix_service  # noqa: E402
from app.services.evidence_collectors import collect_evidence  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# ========== 1. Zabbix 拉模式轮询 ==========
state = {"problems": []}


def fake_rpc(method, params, auth_token=None):
    if method == "problem.get":
        return state["problems"]
    if method == "host.get":
        return [{"hostid": "1", "host": "poll-host", "name": "poll-host"}]
    if method == "item.get":
        return [
            {"itemid": "11", "key_": "system.cpu.load", "name": "CPU load", "lastvalue": "8.5", "units": "", "lastclock": "1766000000"},
            {"itemid": "12", "key_": "vm.memory.util", "name": "Memory util", "lastvalue": "91", "units": "%", "lastclock": "1766000000"},
        ]
    raise RuntimeError("unexpected method " + method)


zabbix_service._rpc = fake_rpc
settings.zabbix_api_url = "http://zbx.local"
settings.zabbix_api_token = "zbx-token"
settings.zabbix_poll_interval = 0

st = client.get("/api/integrations/status").json()
check("p3.status_configured", st["zabbix"]["configured"] is True and st["remediation_executor"]["configured"] is False, str(st))

# 无问题时 poll 返回空
r = client.post("/api/integrations/zabbix/poll")
check("p3.poll_empty", r.status_code == 200 and r.json()["created_alerts"] == 0 and r.json()["polled"] == 0, r.text[:200])

problem = {
    "eventid": "9001", "objectid": "700", "name": "High CPU during poll", "clock": "1766000000",
    "severity": "4", "hosts": [{"hostid": "1", "name": "poll-host"}],
    "tags": [{"tag": "service", "value": "poll-svc"}, {"tag": "cluster", "value": "poll-cluster"}],
}
state["problems"] = [problem]
r = client.post("/api/integrations/zabbix/poll")
res = r.json()
check("p3.poll_creates", r.status_code == 200 and res["created_alerts"] == 1 and len(res["new_incidents"]) == 1, r.text[:300])
inc_id = res["new_incidents"][0]
d = client.get(f"/api/incidents/{inc_id}").json()
a = d["alerts"][0]
check("p3.poll_mapping", a["source"] == "zabbix" and a["service"] == "poll-svc" and a["cluster"] == "poll-cluster"
      and a["severity"] == "critical" and a["instance"] == "poll-host", str({k: a[k] for k in ("source", "service", "cluster", "severity", "instance")}))

# 同一问题再 poll → 去重
r = client.post("/api/integrations/zabbix/poll")
check("p3.poll_dedupe", r.json()["deduped_alerts"] == 1 and r.json()["created_alerts"] == 0, r.text[:200])

# 问题消失 → 合成 resolved，事件自动收敛
state["problems"] = []
r = client.post("/api/integrations/zabbix/poll")
check("p3.poll_resolved", r.json()["resolved_alerts"] == 1, r.text[:200])
d = client.get(f"/api/incidents/{inc_id}").json()
check("p3.poll_incident_closed", d["status"] == "resolved", d["status"])

# ========== 2. Zabbix 证据采集 ==========
ev = collect_evidence({"alerts": [{"source": "zabbix", "instance": "poll-host"}]})
texts = [e["content"] for e in ev if e["source"] == "zabbix"]
check("p3.evidence_collected", any("CPU load" in t and "8.5" in t for t in texts), str(ev))
ev_other = collect_evidence({"alerts": [{"source": "alertmanager", "instance": "x"}]})
check("p3.evidence_skip_other_source", not any(e["source"] == "zabbix" for e in ev_other), str(ev_other))

settings.zabbix_api_url = ""
settings.zabbix_api_token = ""
st = client.get("/api/integrations/status").json()
check("p3.status_unconfigured", st["zabbix"]["configured"] is False)
r = client.post("/api/integrations/zabbix/poll")
check("p3.poll_not_configured_400", r.status_code == 400, r.text[:200])

# ========== 3. 自愈 M3：外部执行通道 + 回调验签 ==========
settings.remediation_mode = "executable"
r = client.post("/api/webhooks/generic", json={"alertname": "HighMemoryUsage", "severity": "critical", "service": "exec-svc",
                                               "cluster": "prod-k8s", "summary": "内存使用率 95%，OOM 风险"})
check("p3.alert_created", r.status_code == 200 and r.json()["created_alerts"] == 1, r.text[:200])
m3_inc = r.json()["new_incidents"][0]
r = client.post("/api/remediation/plans", json={"incident_id": m3_inc})
plan = r.json()
check("p3.plan_executable", r.status_code == 200 and plan["mode"] == "executable", r.text[:300])
pid = plan["id"]
action_ids = [a["id"] for a in plan["actions"]]
check("p3.plan_has_actions", len(action_ids) >= 1, str(plan["actions"])[:200])

captured = {}


def fake_dispatch(plan_id, payload):
    captured["plan_id"] = plan_id
    captured["payload"] = payload
    return {"sent": True, "status_code": 200, "response": "accepted"}


executor_service.dispatch_execution = fake_dispatch
settings.remediation_executor_url = "http://executor.local/run"
settings.remediation_signing_secret = "s3cr3t-sign"

r = client.post(f"/api/remediation/plans/{pid}/approve", json={"approved_by": "alice", "comment": "ok"})
plan = r.json()
check("p3.approve_dispatches", r.status_code == 200 and plan["status"] == "executing" and captured.get("plan_id") == pid, r.text[:300])
check("p3.dispatch_payload", captured["payload"]["event"] == "remediation.execute"
      and captured["payload"]["callback_url"] == f"/api/remediation/plans/{pid}/callback"
      and len(captured["payload"]["actions"]) >= 1, str(captured["payload"])[:300])
check("p3.dispatch_recorded", (plan.get("result") or {}).get("dispatch", {}).get("sent") is True)

# 回调：签名错误 / 缺失 → 401
body = json.dumps({"executed_by": "remediation-bot",
                   "items": [{"action_id": aid, "status": "done", "output": "ok"} for aid in action_ids]}).encode()
r = client.post(f"/api/remediation/plans/{pid}/callback", content=body,
                headers={"Content-Type": "application/json", "X-Signature": "deadbeef"})
check("p3.callback_bad_sig_401", r.status_code == 401, r.text[:200])
r = client.post(f"/api/remediation/plans/{pid}/callback", content=body, headers={"Content-Type": "application/json"})
check("p3.callback_no_sig_401", r.status_code == 401, r.text[:200])

# 正确签名 → 200，动作全部完成，计划 succeeded
sig = executor_service.sign("s3cr3t-sign", body)
r = client.post(f"/api/remediation/plans/{pid}/callback", content=body,
                headers={"Content-Type": "application/json", "X-Signature": sig})
plan = r.json()
check("p3.callback_ok", r.status_code == 200 and plan["status"] == "succeeded", r.text[:300])
check("p3.callback_actions_done", all(a["status"] == "done" for a in plan["actions"]), str([a["status"] for a in plan["actions"]]))
check("p3.callback_actor", (plan.get("result") or {}).get("recorded_by") == "remediation-bot", str(plan.get("result"))[:200])

# 无签名密钥时回调直接拒绝
settings.remediation_signing_secret = ""
r = client.post(f"/api/remediation/plans/{pid}/callback", content=body,
                headers={"Content-Type": "application/json", "X-Signature": sig})
check("p3.callback_secret_missing_401", r.status_code == 401, r.text[:200])

# HMAC 工具函数
check("p3.hmac_verify", executor_service.verify("k", b"abc", executor_service.sign("k", b"abc")) is True
      and executor_service.verify("k", b"abc", "bad") is False)

settings.remediation_executor_url = ""
settings.remediation_signing_secret = ""
settings.remediation_mode = "advice"

print("\n========== P3 全部通过：%d 项 ==========" % len(PASSED))
