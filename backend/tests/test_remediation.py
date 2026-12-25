"""故障自愈（M2）冒烟测试：python3 tests/test_remediation.py"""
import json
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-remed-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["REMEDIATION_MODE"] = "advice"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import remediation_service as svc  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


client.post("/api/assets/seed")
client.post("/api/demo/seed")
incidents = client.get("/api/incidents").json()
checkout = [i for i in incidents if i["service"] == "checkout-api" and i["cluster"] == "prod-k8s"][0]
node_inc = [i for i in incidents if i["service"] == "node"][0]
assets = client.get("/api/assets").json()
hot_asset = [a for a in assets if max(a.get("metrics", {}).values() or [0]) >= 88][0]

# ---------- 1. L0 建议：事件 → 计划 ----------
r = client.post("/api/remediation/plans", json={"incident_id": checkout["id"]})
check("plan.create", r.status_code == 200, r.text[:300])
plan = r.json()
check("plan.mode_advice", plan["mode"] == "advice" and plan["status"] == "draft", f"{plan['mode']}/{plan['status']}")
acts = plan["actions"]
check("plan.actions_nonempty", len(acts) >= 2, str([a["action_key"] for a in acts]))
keys = {a["action_key"] for a in acts}
check("plan.whitelist_only", keys <= set(svc.ACTION_CATALOG.keys()), str(keys))
check("plan.memory_actions", "scale_up" in keys and "restart_pod" in keys, str(keys))
check("plan.rollback_from_change", "rollback_deploy" in keys, str(keys))
check("plan.summary_text", "最高风险" in plan["summary"] and "L0" in plan["summary"], plan["summary"])
check("plan.fallback_flag", plan["fallback"] is True)

# 节点事件 → drain_node
r = client.post("/api/remediation/plans", json={"incident_id": node_inc["id"]})
check("plan.node", r.status_code == 200 and any(a["action_key"] == "drain_node" for a in r.json()["actions"]),
      str([a["action_key"] for a in r.json()["actions"]]))

# ---------- 2. 资产 → 计划 ----------
r = client.post("/api/remediation/plans", json={"asset_ids": [hot_asset["id"]]})
check("plan.asset", r.status_code == 200 and len(r.json()["actions"]) >= 1, r.text[:200])
check("plan.asset_target", all(a["target"] == hot_asset["id"] for a in r.json()["actions"]), str(r.json()["actions"])[:200])

# ---------- 3. 参数校验 ----------
check("plan.no_target", client.post("/api/remediation/plans", json={}).status_code == 400)
check("plan.missing_incident", client.post("/api/remediation/plans", json={"incident_id": 999999}).status_code == 400)
check("plan.missing_asset", client.post("/api/remediation/plans", json={"asset_ids": ["nope"]}).status_code == 400)
check("plan.detail_404", client.get("/api/remediation/plans/999999").status_code == 404)
check("plan.approve_404", client.post("/api/remediation/plans/999999/approve", json={}).status_code == 404)

# ---------- 4. 白名单校验（LLM 输出未知动作 / 高风险动作） ----------
orig_chat = svc.chat
try:
    settings.llm_enabled = True
    settings.llm_model = "mock"

    def fake_llm(system, user):
        return {"ok": True, "text": json.dumps({"summary": "llm", "actions": [
            {"action_key": "rm_rf", "target": "x", "reason": "unknown"},
            {"action_key": "delete_resource", "target": "y", "reason": "high risk"},
            {"action_key": "restart_pod", "target": "z", "reason": "low risk"},
        ]})}

    svc.chat = fake_llm
    r = client.post("/api/remediation/plans", json={"incident_id": checkout["id"], "prompt": "测试"})
    check("llm.plan_create", r.status_code == 200 and r.json()["fallback"] is False, r.text[:200])
    acts = r.json()["actions"]
    by_key = {a["action_key"]: a for a in acts}
    check("llm.unknown_action_manual", by_key["rm_rf"]["status"] == "manual_required" and by_key["rm_rf"]["executable"] is False
          and "白名单" in by_key["rm_rf"]["action_name"], str(by_key["rm_rf"]))
    check("llm.high_risk_manual", by_key["delete_resource"]["status"] == "manual_required"
          and by_key["delete_resource"]["executable"] is False, str(by_key["delete_resource"]))
    check("llm.low_risk_pending", by_key["restart_pod"]["status"] == "pending", str(by_key["restart_pod"]))

    svc.chat = lambda s, u: {"ok": True, "text": "not json"}
    r = client.post("/api/remediation/plans", json={"incident_id": checkout["id"]})
    check("llm.bad_json_fallback", r.status_code == 200 and r.json()["fallback"] is True, r.text[:200])
finally:
    svc.chat = orig_chat
    settings.llm_enabled = False

# ---------- 5. L1 审批 / 驳回流程 ----------
settings.remediation_mode = "executable"
r = client.post("/api/remediation/plans", json={"incident_id": checkout["id"]})
p1 = r.json()
check("l1.plan_pending", p1["mode"] == "executable" and p1["status"] == "pending_approval", f"{p1['mode']}/{p1['status']}")
check("l1.actions_pending", all(a["status"] in ("pending", "manual_required") for a in p1["actions"]))

r = client.post(f"/api/remediation/plans/{p1['id']}/approve", json={"approved_by": "lead-a", "comment": "ok"})
check("l1.approve", r.status_code == 200 and r.json()["status"] == "approved" and r.json()["approved_by"] == "lead-a", r.text[:200])
check("l1.approve_again_400", client.post(f"/api/remediation/plans/{p1['id']}/approve", json={}).status_code == 400)
check("l1.reject_after_approve_400", client.post(f"/api/remediation/plans/{p1['id']}/reject", json={"reason": "x"}).status_code == 400)

r = client.post("/api/remediation/plans", json={"incident_id": node_inc["id"]})
p2 = r.json()
check("l1.reject_empty_reason", client.post(f"/api/remediation/plans/{p2['id']}/reject", json={"reason": ""}).status_code == 400)
r = client.post(f"/api/remediation/plans/{p2['id']}/reject", json={"rejected_by": "lead-b", "reason": "先观察"})
check("l1.reject", r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["rejected_reason"] == "先观察", r.text[:200])
check("l1.reject_actions_skipped", all(a["status"] in ("skipped", "manual_required") for a in r.json()["actions"]), str(r.json()["actions"]))

# advice 模式计划不能审批
settings.remediation_mode = "advice"
r = client.post("/api/remediation/plans", json={"incident_id": checkout["id"]})
p3 = r.json()
check("advice.no_approve", client.post(f"/api/remediation/plans/{p3['id']}/approve", json={}).status_code == 400)

# ---------- 6. 结果回填（L0） ----------
acts = p3["actions"]
exec_acts = [a for a in acts if a["status"] == "pending"]
first = exec_acts[0]
r = client.post(f"/api/remediation/plans/{p3['id']}/record-result",
                json={"items": [{"action_id": first["id"], "status": "done", "output": "已手动重启"}], "executed_by": "oncall"})
check("record.partial", r.status_code == 200 and r.json()["status"] == "draft"
      and any(a["id"] == first["id"] and a["status"] == "done" and a["output"] == "已手动重启" for a in r.json()["actions"]),
      r.text[:300])

# 剩余动作回填完成 → succeeded
rest = [{"action_id": a["id"], "status": "skipped" if a["status"] == "manual_required" else "done", "output": "done"}
        for a in acts if a["id"] != first["id"]]
r = client.post(f"/api/remediation/plans/{p3['id']}/record-result", json={"items": rest})
check("record.succeeded", r.status_code == 200 and r.json()["status"] == "succeeded" and r.json()["executed_at"], r.text[:200])
check("record.after_succeeded_400", client.post(f"/api/remediation/plans/{p3['id']}/record-result",
                                                json={"items": [{"action_id": first["id"], "status": "done"}]}).status_code == 400)

# 失败结果
r = client.post("/api/remediation/plans", json={"incident_id": checkout["id"]})
p4 = r.json()
aid = p4["actions"][0]["id"]
r = client.post(f"/api/remediation/plans/{p4['id']}/record-result", json={"items": [{"action_id": aid, "status": "failed", "output": "权限不足"}]})
check("record.failed", r.status_code == 200 and r.json()["status"] == "failed", r.text[:200])
check("record.invalid_action", client.post(f"/api/remediation/plans/{p4['id']}/record-result",
                                           json={"items": [{"action_id": 999999, "status": "done"}]}).status_code == 400)

r = client.post("/api/remediation/plans", json={"incident_id": checkout["id"]})
p5 = r.json()
check("record.invalid_status", client.post(f"/api/remediation/plans/{p5['id']}/record-result",
                                           json={"items": [{"action_id": p5["actions"][0]["id"], "status": "weird"}]}).status_code == 400)
check("record.empty_items", client.post(f"/api/remediation/plans/{p5['id']}/record-result", json={"items": []}).status_code == 400)

# ---------- 7. 列表 / 过滤 / 排序 ----------
settings.remediation_mode = "executable"
pending_plan = client.post("/api/remediation/plans", json={"incident_id": checkout["id"]}).json()
settings.remediation_mode = "advice"
check("list.pending_created", pending_plan["status"] == "pending_approval", pending_plan["status"])
lst = client.get("/api/remediation/plans").json()
check("list.all", len(lst) >= 6 and all("action_count" in x and "max_risk" in x for x in lst))
check("list.order_pending_first", lst[0]["status"] == "pending_approval", str([x["status"] for x in lst[:4]]))
check("list.filter_status", all(x["status"] == "succeeded" for x in client.get("/api/remediation/plans", params={"status": "succeeded"}).json()))
check("list.filter_incident", all(x["incident_id"] == checkout["id"]
                                  for x in client.get("/api/remediation/plans", params={"incident_id": checkout["id"]}).json()))

# ---------- 8. 审计 ----------
actions_seen = [a["action"] for a in client.get("/api/audit?limit=300").json()]
check("audit.remediation", {"remediation.plan", "remediation.approve", "remediation.reject",
                            "remediation.record_result"} <= set(actions_seen), str(sorted(set(actions_seen)))[:300])

settings.remediation_mode = "advice"
print("\n========== 故障自愈全部通过：%d 项 ==========" % len(PASSED))
