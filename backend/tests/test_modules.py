"""运维闭环扩展模块测试：值班升级 / 变更窗口冻结 / SLO-SLA / 定时巡检 / 知识检索 / IM 快捷操作 / 周期报告 PDF。"""
import os
import re
import sys
import tempfile
import urllib.parse
from datetime import datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-modules-"), "test.db")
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
from app.models.models import AuditLog, Evidence, Incident, InspectionRun  # noqa: E402
from app.services import maintenance_service, notifier  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


NOW = datetime.utcnow()


def add_inc(**kw):
    defaults = dict(title="测试事件", service="pay", cluster="prod", severity="critical", status="open",
                    started_at=NOW - timedelta(hours=2), last_seen_at=NOW - timedelta(hours=2))
    defaults.update(kw)
    with SessionLocal() as db:
        inc = Incident(**defaults)
        db.add(inc); db.commit(); db.refresh(inc)
        return inc.id


# ============ 1) 值班排班 + 升级策略 ============
r = client.post("/api/oncall/shifts", json={"user_name": "张值班", "contact": "feishu:@zhang",
                                             "start_at": iso(NOW - timedelta(hours=1)), "end_at": iso(NOW + timedelta(hours=8))})
check("oncall.shift_create", r.status_code == 200 and r.json()["user_name"] == "张值班", r.text[:160])
check("oncall.shift_bad_range", client.post("/api/oncall/shifts", json={"user_name": "x", "start_at": iso(NOW), "end_at": iso(NOW - timedelta(hours=1))}).status_code == 400)
check("oncall.now", client.get("/api/oncall/now").json()["current"]["user_name"] == "张值班")
r = client.post("/api/oncall/policies", json={"name": "默认升级", "steps": [{"after_minutes": 60, "notify": "leader-li"}]})
check("oncall.policy_create", r.status_code == 200 and r.json()["steps"][0]["after_minutes"] == 60)
orig_notify_text = notifier.notify_text
notifier.notify_text = lambda db, *a, **k: {"sent": True, "provider": "test"}
inc1 = add_inc(title="支付排队超时", service="pay", started_at=NOW - timedelta(minutes=90))
r = client.post("/api/oncall/escalate/run")
esc = r.json()
check("oncall.run_assigned", r.status_code == 200 and esc["assigned"] >= 1 and esc["escalated"] >= 1, str(esc)[:200])
with SessionLocal() as db:
    inc = db.get(Incident, inc1)
    check("oncall.assigned_and_escalated", inc.assignee == "leader-li" and inc.escalated_level == 1, f"{inc.assignee} {inc.escalated_level}")
    evs = db.query(Evidence).filter(Evidence.incident_id == inc1, Evidence.source == "oncall").all()
    check("oncall.evidence", len(evs) >= 2 and any("超时升级" in e.content for e in evs))
r2 = client.post("/api/oncall/escalate/run").json()
check("oncall.idempotent", r2["escalated"] == 0, str(r2)[:160])
# 通知未发出：不推进 escalated_level（保持原级待重试）
notifier.notify_text = lambda db, *a, **k: {"sent": False, "provider": None, "reason": "no channel"}
inc_nf = add_inc(title="通知失败只读事件", service="pay", started_at=NOW - timedelta(minutes=95))
r = client.post("/api/oncall/escalate/run")
nf = r.json()
with SessionLocal() as db:
    inc = db.get(Incident, inc_nf)
    check("oncall.notify_failed_no_advance", nf.get("notify_failed", 0) >= 1 and inc.escalated_level == 0, str(nf)[:200])
notifier.notify_text = orig_notify_text

# ============ 2) 变更窗口 / 发布冻结 ============
r = client.post("/api/change-windows", json={"name": "支付发布冻结", "kind": "freeze", "scope": "pay",
                                              "start_at": iso(NOW - timedelta(hours=1)), "end_at": iso(NOW + timedelta(hours=1)),
                                              "reason": "大促保障"})
check("window.create", r.status_code == 200 and r.json()["active"] is True, r.text[:160])
check("window.status_blocked", client.get("/api/change-windows/status?target=pay").json()["allowed"] is False)
# 写指令命中冻结 → 400；只读指令不受影响（R2需绑定事件）
inc_freeze = add_inc(title="冻结测试事件", service="pay")
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-01", "params": {"service": "pay"}, "incident_id": inc_freeze})
check("window.blocks_ops_write", r.status_code == 400 and "发布冻结" in r.json()["detail"], r.text[:160])
r = client.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "pay"})
check("window.allows_readonly", r.status_code == 200 and r.json()["status"] == "succeeded")
# 不影响非冻结范围
r = client.post("/api/ops/runs", json={"template_id": "restart_pod", "target": "prod-k8s",
                                       "params": {"service": "checkout-api", "namespace": "prod"}})
check("window.other_service_ok", r.status_code == 200 and r.json()["status"] == "pending_approval")
wid = client.get("/api/change-windows").json()["windows"][0]["id"]
# 自愈计划审批也被冻结拦截
inc2 = add_inc(title="支付接口 5xx", service="pay")
r = client.post("/api/remediation/plans", json={"incident_id": inc2})
check("window.plan_created", r.status_code == 200, r.text[:160])
plan_id = r.json()["id"]
r = client.post(f"/api/remediation/plans/{plan_id}/approve", json={"approved_by": "ops-a"})
check("window.blocks_remediation_approve", r.status_code == 409 and "发布冻结" in r.json()["detail"], r.text[:160])
# 解冻后恢复
client.delete(f"/api/change-windows/{wid}")
r = client.post(f"/api/remediation/plans/{plan_id}/approve", json={"approved_by": "ops-a"})
check("window.unfreeze_approve_ok", r.status_code == 200, r.text[:160])
# 待审批指令在冻结生效后审批 → 被 400 拦截（执行前复查窗口）
r = client.post("/api/ops/runs", json={"template_id": "restart_pod", "target": "prod-k8s",
                                       "params": {"service": "checkout-api", "namespace": "prod"}})
pend_mid = r.json()
check("window.pending_before_freeze", r.status_code == 200 and pend_mid["status"] == "pending_approval")
r = client.post("/api/change-windows", json={"name": "checkout-api 冻结", "kind": "freeze", "scope": "checkout-api",
                                              "start_at": iso(NOW - timedelta(hours=1)), "end_at": iso(NOW + timedelta(hours=1))})
fw_id = r.json()["id"]
r = client.post(f"/api/ops/runs/{pend_mid['id']}/approve", json={"approved_by": "bob"})
check("window.approve_recheck_400", r.status_code == 400 and "发布冻结" in r.json()["detail"], r.text[:160])
client.delete(f"/api/change-windows/{fw_id}")
# 强制窗口模式
settings.change_window_enforce = True
check("window.enforce_outside_blocked", client.get("/api/change-windows/status?target=order").json()["allowed"] is False)
r = client.post("/api/change-windows", json={"name": "常规变更窗口", "kind": "window", "scope": "all",
                                              "start_at": iso(NOW - timedelta(minutes=30)), "end_at": iso(NOW + timedelta(hours=2))})
check("window.enforce_inside_ok", client.get("/api/change-windows/status?target=order").json()["allowed"] is True)
settings.change_window_enforce = False

# ============ 3) SLO / SLA ============
with SessionLocal() as db:
    # 给 inc1 造 acknowledged 证据（MTTA=3 分钟）并解决（MTTR=20 分钟）
    db.add(Evidence(incident_id=inc1, type="action", source="user", content="Incident acknowledged",
                    created_at=NOW - timedelta(minutes=117)))
    db.commit()
    inc = db.get(Incident, inc1)
    inc.resolved_at = NOW - timedelta(minutes=100)
    inc.status = "resolved"
    db.commit()
inc3 = add_inc(title="订单延迟", service="order", cluster="prod", severity="warning",
               started_at=NOW - timedelta(minutes=40), resolved_at=NOW - timedelta(minutes=25), status="resolved")
with SessionLocal() as db:
    db.add(Evidence(incident_id=inc3, type="action", source="user", content="Incident acknowledged",
                    created_at=NOW - timedelta(minutes=38)))
    db.commit()
r = client.post("/api/slos", json={"name": "支付可用性 SLO", "service": "pay", "availability_target": 99.9,
                                   "mtta_target_min": 5, "mttr_target_min": 30, "window_days": 30})
check("slo.create", r.status_code == 200 and r.json()["service"] == "pay", r.text[:160])
check("slo.bad_target", client.post("/api/slos", json={"name": "x", "availability_target": 85}).status_code == 400)
ov = client.get("/api/sla/overview?days=30").json()
o = ov["overall"]
check("sla.overall", o["incidents"] >= 3 and o["resolved"] >= 2 and o["mtta_avg_min"] is not None
      and o["mttr_avg_min"] is not None and "availability_pct" in o and "budget_remaining_pct" in o, str(o)[:250])
check("sla.slo_row", len(ov["slos"]) == 1 and ov["slos"][0]["service"] == "pay" and ov["slos"][0]["incidents"] >= 2
      and ov["slos"][0]["sla_compliance_pct"] is not None and ov["slos"][0]["status"] in ("ok", "at_risk", "breached"))
svcs = {s["service"]: s for s in ov["services"]}
check("sla.services", "pay" in svcs and "order" in svcs and svcs["order"]["mttr_avg_min"] == 15.0, str(svcs.get("order"))[:200])
check("sla.daily", len(ov["daily"]) >= 30 and sum(d["incidents"] for d in ov["daily"]) >= 3)
r = client.get("/api/sla/export?days=30")
check("sla.export_csv", r.status_code == 200 and r.text.startswith("scope,name,window_days") and "service,pay" in r.text)

# ============ 4) 定时巡检任务 ============
r = client.post("/api/inspections/plans", json={"name": "磁盘巡检-正常", "template_id": "disk_usage", "target": "web-01",
                                                "params": {"threshold": 90}, "interval_minutes": 60})
check("inspect.plan_create", r.status_code == 200 and r.json()["template_id"] == "disk_usage", r.text[:160])
p_normal = r.json()["id"]
r = client.post(f"/api/inspections/plans/{p_normal}/run")
d = r.json()
check("inspect.ok_no_incident", r.status_code == 200 and d["status"] == "ok" and d["incident_id"] is None, str(d)[:200])
r = client.post("/api/inspections/plans", json={"name": "磁盘巡检-告警", "template_id": "disk_usage", "target": "web-02",
                                                "params": {"threshold": 50}, "interval_minutes": 60})
check("inspect.plan_anomaly_create", r.status_code == 200, r.text[:160])
p_anom = r.json()["id"]
r = client.post(f"/api/inspections/plans/{p_anom}/run")
d2 = r.json()
check("inspect.anomaly_incident", r.status_code == 200 and d2["status"] == "anomaly" and d2["incident_id"], str(d2)[:240])
with SessionLocal() as db:
    inc = db.get(Incident, d2["incident_id"])
    check("inspect.incident_fields", inc is not None and inc.service == "web-02" and inc.cluster == "inspection" and "巡检异常" in inc.title)
check("inspect.non_readonly_blocked", client.post("/api/inspections/plans", json={"name": "x", "template_id": "restart_pod", "target": "prod-k8s", "params": {"service": "a", "namespace": "b"}}).status_code == 400)
r = client.post("/api/inspections/plans", json={"name": "待到期巡检", "template_id": "disk_usage", "target": "web-03", "interval_minutes": 30})
r = client.post("/api/inspections/run-due")
check("inspect.run_due", r.status_code == 200 and r.json()["count"] >= 1, r.text[:200])
runs = client.get("/api/inspections/runs").json()["runs"]
check("inspect.runs_list", len(runs) >= 3 and runs[0]["plan_name"])

# ============ 5) 知识检索 ============
r = client.post("/api/runbooks", json={"name": "支付超时排查手册", "service": "pay", "symptom": "支付接口超时",
                                       "steps_md": "1. 检查数据库连接数 2. 查看慢查询日志 3. 清理连接池"})
check("kb.runbook_create", r.status_code == 200, r.text[:160])
r = client.get("/api/knowledge/search?q=" + urllib.parse.quote("支付超时"))
kb = r.json()
check("kb.search_hit", r.status_code == 200 and kb["results"] and kb["results"][0]["type"] == "runbook"
      and "支付" in kb["results"][0]["title"], str(kb)[:200])
r = client.get("/api/knowledge/search?q=" + urllib.parse.quote("慢查询 连接池"))
kb2 = r.json()
check("kb.search_body", kb2["results"] and any("慢查询" in x["snippet"] or "慢查询" in x["title"] for x in kb2["results"]))
check("kb.empty", client.get("/api/knowledge/search?q=").json()["total"] == 0)

# ============ 6) IM 快捷操作（双向交互） ============
inc_im = add_inc(title="IM 测试事件", service="order", started_at=NOW - timedelta(minutes=10))
links = client.get(f"/api/incidents/{inc_im}/im-links").json()
check("im.links", links["ack_url"].startswith("http") and "action=ack" in links["ack_url"] and "action=resolve" in links["resolve_url"])
ack_tok = urllib.parse.parse_qs(urllib.parse.urlparse(links["ack_url"]).query)["token"][0]
path = links["ack_url"].replace(settings.public_base_url.rstrip("/"), "")
r = client.get(path)
check("im.page", r.status_code == 200 and "确认认领" in r.text and "im-action/confirm" in r.text)
r = client.post(f"/api/incidents/{inc_im}/im-action/confirm", data={"action": "ack", "token": ack_tok, "actor": ""})
check("im.actor_required", r.status_code == 400)
r = client.post(f"/api/incidents/{inc_im}/im-action/confirm", data={"action": "ack", "token": "bad.token", "actor": "wang"})
check("im.bad_token", r.status_code == 403)
r = client.post(f"/api/incidents/{inc_im}/im-action/confirm", data={"action": "ack", "token": ack_tok, "actor": "oncall-wang"})
check("im.ack_ok", r.status_code == 200 and "已确认认领" in r.text)
res_tok = urllib.parse.parse_qs(urllib.parse.urlparse(links["resolve_url"]).query)["token"][0]
r = client.post(f"/api/incidents/{inc_im}/im-action/confirm", data={"action": "resolve", "token": res_tok, "actor": "oncall-wang"})
check("im.resolve_ok", r.status_code == 200 and "已标记解决" in r.text)
with SessionLocal() as db:
    inc = db.get(Incident, inc_im)
    evs = db.query(Evidence).filter(Evidence.incident_id == inc_im, Evidence.source == "im").all()
    audits = [a.action for a in db.query(AuditLog).filter(AuditLog.action.like("incident.im_%")).all()]
check("im.state_and_evidence", inc.status == "resolved" and any("acknowledged" in e.content.lower() for e in evs))
check("im.audit", {"incident.im_ack", "incident.im_resolve"} <= set(audits))
r = client.post(f"/api/incidents/{inc_im}/im-action/confirm", data={"action": "ack", "token": ack_tok, "actor": "wang"})
check("im.resolved_conflict", r.status_code == 409)
# token 一次性：已使用链接 GET 也 409 链接已使用
r = client.get(path)
check("im.token_one_time_get", r.status_code == 409 and "已使用" in r.text)
# 告警通知正文自动附带 IM 快捷操作链接
captured = {}
orig_send = notifier.send_message
notifier.send_message = lambda title, text, severity=None, force=False: (captured.update({"text": text}), {"sent": True, "provider": "test"})[1]
try:
    notifier.notify_incident({"id": inc_im, "title": "t", "service": "order", "cluster": "prod", "namespace": "default",
                              "alert_count": 1, "confidence": 50, "root_cause": "x"}, event="firing")
finally:
    notifier.send_message = orig_send
check("im.notify_embeds_links", "确认认领:" in captured.get("text", "") and "标记解决:" in captured.get("text", "")
      and "im-action" in captured.get("text", ""), str(captured)[:200])

# ============ 7) 周期运行报告（Markdown + PDF） ============
r = client.get("/api/reports/periodic?days=7")
rep = r.json()
check("report.periodic_md", r.status_code == 200 and "周期运行报告" in rep["markdown"] and "SLA" in rep["markdown"]
      and "错误预算" in rep["markdown"] and rep["stats"]["days"] == 7, str(rep.get("stats"))[:200])
r = client.get("/api/reports/periodic/export?days=7&format=md")
check("report.export_md", r.status_code == 200 and r.text.startswith("# AIOps Artisan"))
r = client.get("/api/reports/periodic/export?days=7&format=pdf")
check("report.export_pdf", r.status_code == 200 and r.content[:4] == b"%PDF" and len(r.content) > 2000
      and "application/pdf" in r.headers.get("content-type", ""), f"{r.status_code} {len(r.content)}")
check("report.bad_format", client.get("/api/reports/periodic/export?format=xls").status_code == 400)

# 巡检恢复正常 → 发 resolved 自动收敛对应事件（只开不关被修）
from app.models.models import InspectionPlan  # noqa: E402
from app.services import slo_service as _slo  # noqa: E402
with SessionLocal() as db:
    pl = db.get(InspectionPlan, p_anom)
    pl.params = {"threshold": 90}
    db.commit()
r = client.post(f"/api/inspections/plans/{p_anom}/run")
d3 = r.json()
check("inspect.recovered_ok", r.status_code == 200 and d3["status"] == "ok" and d3["incident_id"] is None, str(d3)[:200])
with SessionLocal() as db:
    inc_rec = db.get(Incident, d2["incident_id"])
    check("inspect.recovered_incident_closed", inc_rec.status == "resolved" and inc_rec.resolved_at is not None, inc_rec.status)
# 可用性 downtime 区间并集（并发事件不重复扣时）
_dt = NOW.replace(microsecond=0)
_rs = [
    {"started_at": _dt - timedelta(minutes=30), "resolved_at": _dt - timedelta(minutes=20)},
    {"started_at": _dt - timedelta(minutes=25), "resolved_at": _dt - timedelta(minutes=10)},
]
check("slo.downtime_union", abs(_slo._downtime_minutes(_rs, _dt - timedelta(hours=1), _dt) - 20.0) < 0.01,
      str(_slo._downtime_minutes(_rs, _dt - timedelta(hours=1), _dt)))

# 8) 保留清理覆盖新表
with SessionLocal() as db:
    pv = maintenance_service.preview(db, 30)
check("retention.new_tables", all(k in pv["counts"] for k in ("ops_runs", "inspection_runs", "change_windows", "oncall_shifts", "im_action_uses")), str(pv["counts"]))

print(f"\n运维闭环扩展模块全部通过：{len(PASSED)} 项")
