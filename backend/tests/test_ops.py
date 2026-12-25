"""运维指令演示闭环测试（白名单模板/参数注入校验/低中高风险审批/模拟执行/回调/证据/审计）。"""
import hashlib
import hmac
import json
import os
import re
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-ops-"), "test.db")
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
from app.models.models import AuditLog, Evidence, Incident  # noqa: E402
from app.services import executor_service, notifier  # noqa: E402

settings.demo_risk_bypass = True  # 本地测试：允许无通知渠道时演示 IM 审批
client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# ---- 打桩通知 ----
notify_calls = []
notify_mode = {"sent": False}


def fake_notify_text(db, title, text, *, event="firing", severity="critical", force=True):
    notify_calls.append({"title": title, "text": text, "event": event, "severity": severity})
    return {"sent": notify_mode["sent"], "provider": "feishu" if notify_mode["sent"] else None,
            "reason": "" if notify_mode["sent"] else "no channel (demo)"}


notifier.notify_text = fake_notify_text

# ---- 模板列表 ----
r = client.get("/api/ops/commands")
check("commands.200", r.status_code == 200)
cmds = {c["id"]: c for c in r.json()["commands"]}
check("commands.templates", {"disk_usage", "service_status", "k8s_pods", "restart_pod", "restart_service", "check_disk_inode"} <= set(cmds))
check("commands.risks", cmds["disk_usage"]["risk"] == "low" and cmds["restart_pod"]["risk"] == "medium" and cmds["restart_service"]["risk"] == "high")
check("commands.readonly_flags", cmds["disk_usage"]["readonly"] is True and cmds["restart_service"]["readonly"] is False)

# ---- 低危：直接执行（演示模拟器） ----
r = client.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01", "requested_by": "alice"})
check("low.create", r.status_code == 200, r.text[:200])
run = r.json()
check("low.succeeded", run["status"] == "succeeded" and run["exit_code"] == 0, str(run))
check("low.simulated", run["simulated"] is True and "演示模拟执行器" in run["output"] and "Filesystem" in run["output"])
check("low.precheck", run["precheck_result"].get("status") == "pass" and len(run["precheck_result"].get("checks", [])) >= 4)
check("low.auto_approved", run["approved_by"] == "alice" and run["duration_ms"] is not None)

# 带参数模板：service_status
r = client.post("/api/ops/runs", json={"template_id": "service_status", "target": "web-01", "params": {"service": "nginx"}})
run2 = r.json()
check("low.params_render", run2["status"] == "succeeded" and "nginx.service" in run2["output"] and "systemctl status nginx" in run2["command_rendered"])

# ---- 注入 / 越权校验 ----
r = client.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01; rm -rf /"})
check("guard.target_injection", r.status_code == 400 and "target" in r.json()["detail"])
r = client.post("/api/ops/runs", json={"template_id": "service_status", "target": "web-01", "params": {"service": "nginx;reboot"}})
check("guard.param_injection", r.status_code == 400 and "service" in r.json()["detail"])
r = client.post("/api/ops/runs", json={"template_id": "service_status", "target": "web-01", "params": {}})
check("guard.missing_param", r.status_code == 400 and "缺少必填参数" in r.json()["detail"])
r = client.post("/api/ops/runs", json={"template_id": "rm_rf", "target": "web-01"})
check("guard.unknown_template", r.status_code == 400 and "模板" in r.json()["detail"])

# ---- 中危：UI 审批 ----
r = client.post("/api/ops/runs", json={"template_id": "restart_pod", "target": "prod-k8s",
                                       "params": {"service": "checkout-api", "namespace": "prod"}, "requested_by": "alice"})
mid = r.json()
check("medium.pending", mid["status"] == "pending_approval" and mid["approved_by"] is None and mid["output"] == "")
check("medium.rendered", mid["command_rendered"] == "rollout restart deploy/checkout-api -n prod")
r = client.post(f"/api/ops/runs/{mid['id']}/approve", json={"approved_by": "bob", "comment": "ok"})
m2 = r.json()
check("medium.approved_executed", r.status_code == 200 and m2["status"] == "succeeded" and m2["approved_by"] == "bob")
check("medium.output", "deployment.apps/checkout-api restarted" in m2["output"])

r = client.post("/api/ops/runs", json={"template_id": "restart_pod", "target": "prod-k8s",
                                       "params": {"service": "order-api", "namespace": "prod"}})
mid2 = r.json()
r = client.post(f"/api/ops/runs/{mid2['id']}/reject", json={"rejected_by": "bob", "reason": "变更窗口未到"})
check("medium.rejected", r.status_code == 200 and r.json()["status"] == "rejected" and "变更窗口" in r.json()["rejected_reason"])
r = client.post(f"/api/ops/runs/{mid2['id']}/approve", json={"approved_by": "bob"})
check("medium.reject_no_exec", r.status_code == 400)

# ---- 高危：IM 审批（未配置渠道 → 演示模拟） ----
notify_mode["sent"] = False
notify_calls.clear()
# R2 写操作必须绑定事件
db = SessionLocal(); inc = Incident(title="ops-test", severity="warning", status="open", service="nginx"); db.add(inc); db.commit(); db.refresh(inc); inc_id=inc.id; db.close()
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-01",
                                       "params": {"service": "nginx"}, "requested_by": "alice", "incident_id": inc_id})
hi = r.json()
check("high.pending", hi["status"] == "pending_approval" and hi["risk"] == "high")
check("high.notify_called", len(notify_calls) == 1 and "高危运维指令待审批" in notify_calls[0]["title"] and "通过: http" in notify_calls[0]["text"])
check("high.ra_pending", hi["risk_approval"].get("status") == "pending" and hi["risk_approval"].get("sent") is False)
# 高危不能用普通 /approve
r = client.post(f"/api/ops/runs/{hi['id']}/approve", json={"approved_by": "bob"})
check("high.normal_approve_blocked", r.status_code == 400 and "IM" in r.json()["detail"])
# 演示模拟 IM 审批
r = client.post(f"/api/ops/runs/{hi['id']}/demo-approve")
d = r.json()
check("high.demo_approve", r.status_code == 200 and d["status"] == "succeeded" and d["risk_approval"].get("demo") is True)
check("high.ansible_output", "PLAY RECAP" in d["output"] and "ansible-playbook playbooks/restart_service.yml" in d["command_rendered"] and "service=nginx" in d["command_rendered"])

# ---- 高危：真实签名链接流程（mock 通知 sent=True） ----
notify_mode["sent"] = True
notify_calls.clear()
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-02",
                                       "params": {"service": "redis"}, "requested_by": "alice", "incident_id": inc_id})
hi2 = r.json()
text = notify_calls[-1]["text"]
m = re.search(r"通过: (http\S+)", text)
check("link.message_has_url", bool(m))
approve_url = m.group(1)
path = approve_url.replace(settings.public_base_url.rstrip("/"), "")
r = client.get(path)
check("link.form_page", r.status_code == 200 and "确认通过并执行" in r.text and "web-02" in r.text)
# 演示模拟审批在已发送通知时被拒
r = client.post(f"/api/ops/runs/{hi2['id']}/demo-approve")
check("link.demo_blocked", r.status_code == 400 and "审批链接" in r.json()["detail"])
# 无审批人
token = approve_url.split("token=")[1]
r = client.post(f"/api/ops/runs/{hi2['id']}/risk-approval/confirm", data={"decision": "approve", "token": token, "approver": ""})
check("link.approver_required", r.status_code == 400)
# 白名单
settings.risk_approval_approvers = "alice,bob"
r = client.post(f"/api/ops/runs/{hi2['id']}/risk-approval/confirm", data={"decision": "approve", "token": token, "approver": "mallory"})
check("link.whitelist_denied", r.status_code == 403)
settings.risk_approval_approvers = ""
# 通过
r = client.post(f"/api/ops/runs/{hi2['id']}/risk-approval/confirm", data={"decision": "approve", "token": token, "approver": "bob", "comment": "窗口确认"})
check("link.approved", r.status_code == 200 and "已通过" in r.text)
r = client.get(f"/api/ops/runs/{hi2['id']}")
d2 = r.json()
check("link.executed", d2["status"] == "succeeded" and d2["approved_by"] == "bob" and d2["risk_approval"].get("token_used") is True)
# 重放：GET 409 / POST 409
r = client.get(path)
check("link.replay_get", r.status_code == 409)
r = client.post(f"/api/ops/runs/{hi2['id']}/risk-approval/confirm", data={"decision": "approve", "token": token, "approver": "bob"})
check("link.replay_post", r.status_code == 409)

# 驳回链接
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-03", "params": {"service": "redis"}, "incident_id": inc_id})
hi3 = r.json()
text = notify_calls[-1]["text"]
reject_url = re.search(r"驳回: (http\S+)", text).group(1)
r = client.get(reject_url.replace(settings.public_base_url.rstrip("/"), ""))
check("link.reject_page", r.status_code == 200 and "确认驳回" in r.text)
r = client.post(f"/api/ops/runs/{hi3['id']}/risk-approval/confirm", data={"decision": "reject", "token": reject_url.split("token=")[1], "approver": "bob"})
check("link.rejected", r.status_code == 200 and "已驳回" in r.text)
check("link.rejected_no_output", client.get(f"/api/ops/runs/{hi3['id']}").json()["status"] == "rejected")

# ---- 事件证据 ----
with SessionLocal() as db:
    inc = Incident(title="测试事件", service="checkout-api", cluster="prod-k8s", status="open")
    db.add(inc)
    db.commit()
    inc_id = inc.id
r = client.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01", "incident_id": inc_id})
check("evidence.run_ok", r.json()["status"] == "succeeded" and r.json()["incident_id"] == inc_id)
with SessionLocal() as db:
    evs = db.query(Evidence).filter(Evidence.incident_id == inc_id, Evidence.source == "ops_runner").all()
    check("evidence.written", len(evs) == 1 and "运维指令" in evs[0].content and evs[0].type == "action")
    audits = [a.action for a in db.query(AuditLog).all()]
check("audit.entries", {"ops.run.create", "ops.run.execute", "ops.run.approve", "ops.run.reject", "ops.risk_approval_requested", "ops.risk_approval_approved", "ops.risk_approval_rejected"} <= set(audits), str(set(audits)))

# ---- 列表分页 ----
r = client.get("/api/ops/runs?limit=2")
check("list.pagination", r.status_code == 200 and len(r.json()["runs"]) == 2 and int(r.headers.get("X-Total-Count", "0")) >= 8)
check("list.desc", r.json()["runs"][0]["id"] > r.json()["runs"][1]["id"])

# ---- 外部执行器 + 回调 ----
notify_mode["sent"] = True
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-04", "params": {"service": "nginx"}, "incident_id": inc_id})
ext = r.json()
approve_url = re.search(r"通过: (http\S+)", notify_calls[-1]["text"]).group(1)

orig_url = settings.ops_executor_url
orig_post = executor_service.post_signed
settings.ops_executor_url = "http://executor.local/dispatch"
dispatches = []


def fake_post(url, payload):
    dispatches.append({"url": url, "payload": payload})
    return {"sent": True, "status_code": 200, "json": None}


executor_service.post_signed = fake_post
r = client.post(f"/api/ops/runs/{ext['id']}/risk-approval/confirm",
                data={"decision": "approve", "token": approve_url.split("token=")[1], "approver": "bob"})
check("ext.approved", r.status_code == 200, f"{r.status_code} {r.text[:400]}")
settings.remediation_signing_secret = "cb-secret"  # 回调验签密钥（审批 token 也回落到它，故放在审批之后）
d3 = client.get(f"/api/ops/runs/{ext['id']}").json()
check("ext.running", d3["status"] == "running" and d3["simulated"] is False and len(dispatches) == 1)
check("ext.payload", dispatches[0]["payload"]["event"] == "ops.command" and dispatches[0]["payload"]["target"] == "web-04"
      and dispatches[0]["payload"]["template_id"] == "restart_service")
# 回调验签
cb = {"output": "changed: [web-04]\nPLAY RECAP ok=3 changed=1", "exit_code": 0, "executed_by": "awx-tower"}
raw = json.dumps(cb).encode()
sig = hmac.new(b"cb-secret", raw, hashlib.sha256).hexdigest()
r = client.post(f"/api/ops/runs/{ext['id']}/callback", content=raw, headers={"Content-Type": "application/json", "X-Signature": "bad"})
check("ext.callback_bad_sig", r.status_code == 401)
r = client.post(f"/api/ops/runs/{ext['id']}/callback", content=raw, headers={"Content-Type": "application/json", "X-Signature": sig})
check("ext.callback_ok", r.status_code == 200 and r.json()["status"] == "succeeded" and "awx-tower" and "PLAY RECAP" in r.json()["output"])
# 回调防重放：同一签名再发 → 409
r = client.post(f"/api/ops/runs/{ext['id']}/callback", content=raw, headers={"Content-Type": "application/json", "X-Signature": sig})
check("ext.callback_replay_409", r.status_code == 409, str(r.status_code))
# 待审批指令不接受回调（绕过审批被堵）
notify_mode["sent"] = True
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-05", "params": {"service": "nginx"}, "incident_id": inc_id})
pend = r.json()
raw2 = json.dumps({"output": "hack", "exit_code": 0}).encode()
sig2 = hmac.new(b"cb-secret", raw2, hashlib.sha256).hexdigest()
r = client.post(f"/api/ops/runs/{pend['id']}/callback", content=raw2, headers={"Content-Type": "application/json", "X-Signature": sig2})
check("ext.callback_pending_409", r.status_code == 409 and "不接受回调" in r.text, r.text[:160])
executor_service.post_signed = orig_post
settings.ops_executor_url = orig_url

# 预检真实探测（OPS_PRECHECK_PROBE）：TCP 不可达 → 预检拦截 400
import socket as _socket
orig_cc = _socket.create_connection
def _boom(*a, **k):
    raise OSError("refused")
_socket.create_connection = _boom
settings.ops_precheck_probe = True
try:
    r = client.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"})
    check("precheck.probe_fail_blocks", r.status_code == 400 and "预检未通过" in r.json()["detail"] and "不可达" in r.json()["detail"], r.text[:200])
    class _Ctx:
        def __enter__(self): return self
        def __exit__(self, *a): return False
    _socket.create_connection = lambda *a, **k: _Ctx()
    r = client.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"})
    check("precheck.probe_ok_passes", r.status_code == 200 and r.json()["status"] == "succeeded", r.text[:200])
finally:
    _socket.create_connection = orig_cc
    settings.ops_precheck_probe = False
print(f"\nALL PASSED: {len(PASSED)} checks")
