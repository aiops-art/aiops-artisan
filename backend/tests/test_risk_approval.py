"""高危动作 IM 人工审批测试（确认表单 + 审批人白名单 + 一次性 token）：python3 tests/test_risk_approval.py"""
import os
import re
import sys
import tempfile
import urllib.parse
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-risk-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["REMEDIATION_MODE"] = "executable"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.models import RemediationAction  # noqa: E402
from app.services import executor_service, notifier, risk_approval  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# ---- 打桩：IM 通知 + 外部执行器 ----
sent_msgs = []


def fake_send_message(title, text, severity=None, force=False):
    sent_msgs.append({"title": title, "text": text})
    return {"sent": True, "provider": notifier.provider_name()}


notifier.send_message = fake_send_message
dispatches = []


def fake_dispatch(plan_id, payload):
    dispatches.append({"plan_id": plan_id, "payload": payload})
    return {"sent": True, "status_code": 200, "response": "ok"}


executor_service.dispatch_execution = fake_dispatch

settings.remediation_mode = "executable"
settings.remediation_executor_url = "http://executor.local/run"
settings.risk_approval_ttl_minutes = 30
settings.risk_approval_approvers = ""


def new_plan(alertname="HighMemoryUsage", service="risk-svc"):
    r = client.post("/api/webhooks/generic", json={"alertname": alertname, "severity": "critical", "service": service,
                                                   "cluster": "prod-k8s", "summary": "内存使用率 96%，OOM 风险"})
    inc = r.json()["new_incidents"][0]
    r = client.post("/api/remediation/plans", json={"incident_id": inc})
    assert r.status_code == 200, r.text
    return r.json()


def mutate(plan_id, fn):
    db = SessionLocal()
    try:
        acts = db.query(RemediationAction).filter(RemediationAction.plan_id == plan_id).order_by(RemediationAction.seq).all()
        fn(acts)
        db.commit()
        return [a.id for a in acts]
    finally:
        db.close()


def mark_first_high(acts):
    acts[0].risk = "high"
    acts[0].status = "manual_required"


def mark_all_high(acts):
    for a in acts:
        a.risk = "high"
        a.status = "manual_required"


def token_of(url: str) -> str:
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["token"][0]


# ========== 1. 含高危动作的计划：先投低/中危 + 发 IM 审批链接 ==========
plan = new_plan()
pid = plan["id"]
check("ra.plan_actions", len(plan["actions"]) >= 2, str(plan["actions"])[:200])
mutate(pid, mark_first_high)
detail = client.get(f"/api/remediation/plans/{pid}").json()
high_id = next(a["id"] for a in detail["actions"] if a["risk"] == "high")
normal_ids = [a["id"] for a in detail["actions"] if a["risk"] != "high"]

r = client.post(f"/api/remediation/plans/{pid}/approve", json={"approved_by": "alice", "comment": ""})
plan = r.json()
check("ra.approve_ok", r.status_code == 200, r.text[:200])
check("ra.im_notified", len(sent_msgs) == 1 and "高危" in sent_msgs[0]["title"] and "通过:" in sent_msgs[0]["text"], str(sent_msgs)[:300])
text = sent_msgs[0]["text"]
approve_url = re.search(r"通过: (\S+)", text).group(1)
reject_url = re.search(r"驳回: (\S+)", text).group(1)
check("ra.links_present", "decision=approve" in approve_url and "decision=reject" in reject_url, text[-200:])
tok = token_of(approve_url)

ra = (plan.get("result") or {}).get("risk_approval") or {}
check("ra.pending_recorded", ra.get("status") == "pending" and ra.get("sent") is True and ra.get("high_risk_action_ids") == [high_id], str(ra))
check("ra.low_dispatched_only", len(dispatches) == 1 and [a["id"] for a in dispatches[0]["payload"]["actions"]] == normal_ids
      and high_id not in [a["id"] for a in dispatches[0]["payload"]["actions"]], str(dispatches)[:300])
check("ra.plan_executing", plan["status"] == "executing", plan["status"])

# ========== 2. GET 仅出确认表单，不改状态 ==========
r = client.get(approve_url)
check("ra.get_confirm_form", r.status_code == 200 and "审批人" in r.text and "risk-approval/confirm" in r.text and "确认通过" in r.text, r.text[:300])
detail = client.get(f"/api/remediation/plans/{pid}").json()
check("ra.get_no_side_effect", next(a for a in detail["actions"] if a["id"] == high_id)["status"] == "manual_required")

# 缺审批人 → 400
r = client.post(f"/api/remediation/plans/{pid}/risk-approval/confirm", data={"decision": "approve", "token": tok, "approver": ""})
check("ra.missing_approver_400", r.status_code == 400 and "审批人" in r.text, r.text[:200])
# 坏 token / 过期 token
r = client.get(f"/api/remediation/plans/{pid}/risk-approval?decision=approve&token=bad.token")
check("ra.bad_token_403", r.status_code == 403, r.text[:200])
expired = risk_approval.make_token(pid, ttl_minutes=-1)
r = client.post(f"/api/remediation/plans/{pid}/risk-approval/confirm", data={"decision": "approve", "token": expired, "approver": "alice"})
check("ra.expired_token_403", r.status_code == 403 and "expired" in r.text, r.text[:200])
r = client.get(f"/api/remediation/plans/{pid}/risk-approval?decision=maybe&token={tok}")
check("ra.bad_decision_400", r.status_code == 400, r.text[:200])

# ========== 3. 表单确认通过：放行 + 二次投递 ==========
r = client.post(f"/api/remediation/plans/{pid}/risk-approval/confirm",
                data={"decision": "approve", "token": tok, "approver": "alice", "comment": "同意扩容"})
check("ra.confirm_approve_200", r.status_code == 200 and "已通过" in r.text, r.text[:200])
detail = client.get(f"/api/remediation/plans/{pid}").json()
check("ra.high_approved", next(a for a in detail["actions"] if a["id"] == high_id)["status"] == "approved")
check("ra.dispatched_high", len(dispatches) == 2 and dispatches[1]["payload"]["event"] == "remediation.execute.high_risk"
      and [a["id"] for a in dispatches[1]["payload"]["actions"]] == [high_id], str(dispatches[1])[:300] if len(dispatches) > 1 else str(len(dispatches)))
ra2 = detail["result"]["risk_approval"]
check("ra.audit_fields", ra2["status"] == "approved" and ra2["decided_by"] == "alice" and ra2.get("decided_ip")
      and ra2.get("comment") == "同意扩容" and ra2.get("token_used") is True, str(ra2))
check("ra.approved_dispatch_recorded", (detail["result"].get("risk_approval_dispatch") or {}).get("sent") is True)

# 一次性 token：重复 GET → 已处理；重复 POST → 409
r = client.get(approve_url)
check("ra.repeat_get_used", r.status_code == 200 and "已处理" in r.text, r.text[:200])
r = client.post(f"/api/remediation/plans/{pid}/risk-approval/confirm",
                data={"decision": "approve", "token": tok, "approver": "alice"})
check("ra.repeat_confirm_409", r.status_code == 409 and "已使用" in r.text, r.text[:200])

# ========== 4. 驳回：高危跳过，计划 rejected ==========
plan2 = new_plan(service="risk-svc-2")
pid2 = plan2["id"]
mutate(pid2, mark_all_high)
before = len(dispatches)
r = client.post(f"/api/remediation/plans/{pid2}/approve", json={"approved_by": "bob", "comment": ""})
plan2 = r.json()
check("ra2.no_exec_dispatch", len(dispatches) == before and plan2["status"] == "approved", f"{len(dispatches)} {plan2['status']}")
reject2 = re.search(r"驳回: (\S+)", sent_msgs[-1]["text"]).group(1)
r = client.get(reject2)
check("ra2.reject_form", r.status_code == 200 and "确认驳回" in r.text, r.text[:200])
r = client.post(f"/api/remediation/plans/{pid2}/risk-approval/confirm",
                data={"decision": "reject", "token": token_of(reject2), "approver": "bob", "comment": "风险太高"})
check("ra2.reject_confirm", r.status_code == 200 and "已驳回" in r.text, r.text[:200])
detail2 = client.get(f"/api/remediation/plans/{pid2}").json()
check("ra2.all_skipped", all(a["status"] == "skipped" for a in detail2["actions"]), str([a["status"] for a in detail2["actions"]]))
check("ra2.plan_rejected", detail2["status"] == "rejected" and detail2["result"]["risk_approval"]["status"] == "rejected", detail2["status"])

# ========== 5. 审批人白名单（大小写不敏感）+ 越权留痕 ==========
settings.risk_approval_approvers = "bob, Carol"
plan3 = new_plan(service="risk-svc-3")
pid3 = plan3["id"]
mutate(pid3, mark_first_high)
client.post(f"/api/remediation/plans/{pid3}/approve", json={"approved_by": "carol", "comment": ""})
tok3 = token_of(re.search(r"通过: (\S+)", sent_msgs[-1]["text"]).group(1))
r = client.get(f"/api/remediation/plans/{pid3}/risk-approval?decision=approve&token={tok3}")
check("ra3.whitelist_hint", "白名单" in r.text and "carol" in r.text.lower(), r.text[:250])
r = client.post(f"/api/remediation/plans/{pid3}/risk-approval/confirm",
                data={"decision": "approve", "token": tok3, "approver": "mallory"})
check("ra3.not_in_whitelist_403", r.status_code == 403 and "白名单" in r.text, r.text[:200])
detail3 = client.get(f"/api/remediation/plans/{pid3}").json()
check("ra3.still_blocked", all(a["status"] == "manual_required" for a in detail3["actions"] if a["risk"] == "high"))
r = client.post(f"/api/remediation/plans/{pid3}/risk-approval/confirm",
                data={"decision": "approve", "token": tok3, "approver": "CAROL"})
check("ra3.whitelist_case_insensitive", r.status_code == 200 and "已通过" in r.text, r.text[:200])
detail3 = client.get(f"/api/remediation/plans/{pid3}").json()
check("ra3.decided_by_recorded", detail3["result"]["risk_approval"]["decided_by"] == "CAROL")
check("ra3.denied_audited", any(a["action"] == "remediation.risk_approval_denied" for a in client.get("/api/audit?limit=100").json()))
settings.risk_approval_approvers = ""

# ========== 6. 密钥变化后旧链接失效 ==========
plan4 = new_plan(service="risk-svc-4")
pid4 = plan4["id"]
mutate(pid4, mark_first_high)
client.post(f"/api/remediation/plans/{pid4}/approve", json={"approved_by": "dave", "comment": ""})
url4 = re.search(r"通过: (\S+)", sent_msgs[-1]["text"]).group(1)
settings.risk_approval_secret = "new-rotated-secret"
r = client.get(url4)
check("ra4.rotated_secret_403", r.status_code == 403, r.text[:200])
settings.risk_approval_secret = ""

# ========== 7. 企微 / 钉钉 / 飞书 通知载荷 ==========
check("notify.wecom_provider", notifier._build_payload("wecom", "T", "B")[0].get("msgtype") == "markdown"
      and "**T**" in notifier._build_payload("wecom", "T", "B")[0]["markdown"]["content"])
check("notify.feishu_payload", notifier._build_payload("feishu", "T", "B")[0]["msg_type"] == "text")
check("notify.dingtalk_payload", notifier._build_payload("dingtalk", "T", "B")[0]["msgtype"] == "text")
settings.notify_provider = "wecom"
check("notify.wecom_name", notifier.provider_name() == "wecom")
settings.notify_provider = "feishu"

settings.remediation_mode = "advice"
settings.remediation_executor_url = ""
print("\n========== 高危动作人工审批全部通过：%d 项 ==========" % len(PASSED))
