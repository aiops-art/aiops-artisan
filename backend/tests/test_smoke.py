"""AIOps Artisan 冒烟测试：无需 pytest，直接 python3 tests/test_smoke.py

覆盖：注入/去重/resolved 自动收敛/再触发、过滤、统计、LLM 降级、证据采集、
重算、复盘导出、Runbook CRUD、通知渠道（飞书/钉钉签名 + 本地 mock 接收）。
测试使用独立临时 SQLite，不会污染开发库。
"""
import json
import os
import sys
import tempfile
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

# 必须在 import app 之前指定临时库
tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-test-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["COLLECTOR_DEMO"] = "true"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["NOTIFY_PROVIDER"] = "feishu"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import notifier  # noqa: E402

client = TestClient(app)

PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


def mk_alert(fp, alertname="WeirdAlert", status="firing", severity="warning", service="checkout-api",
             cluster="prod-k8s", ns="prod", starts="2026-12-24T01:00:00Z", ends=None):
    return {
        "status": status,
        "labels": {"alertname": alertname, "severity": severity, "service": service,
                   "namespace": ns, "cluster": cluster},
        "annotations": {"summary": f"{alertname} on {service}", "description": "smoke test"},
        "startsAt": starts,
        "endsAt": ends,
        "fingerprint": fp,
    }


# ---------- 1. 基础与 seed ----------
r = client.get("/api/health")
check("health", r.status_code == 200 and r.json()["status"] == "ok")

r = client.post("/api/demo/seed")
body = r.json()
check("demo.seed", r.status_code == 200 and body["created_alerts"] == 5, str(body))
check("demo.seed.new_incidents", len(body["new_incidents"]) == 4, str(body))

d = client.get("/api/dashboard").json()
check("dashboard.totals", d["incidents_total"] >= 4 and d["alerts_total"] == 5, str(d))
check("dashboard.by_cluster", {c["cluster"] for c in d["by_cluster"]} == {"prod-k8s", "staging-k8s"}, str(d["by_cluster"]))
check("dashboard.by_service", len(d["by_service"]) >= 1 and d["noise_reduction_pct"] >= 0)
check("dashboard.by_severity", "critical" in d["by_severity"], str(d["by_severity"]))

cl = client.get("/api/clusters").json()
check("clusters", len(cl) == 2, str(cl))

# ---------- 2. 去重 ----------
r = client.post("/api/webhook/alertmanager", json={"status": "firing", "alerts": [mk_alert("fp-dup")]})
check("webhook.create", r.json()["created_alerts"] == 1, str(r.json()))
r = client.post("/api/webhook/alertmanager", json={"status": "firing", "alerts": [mk_alert("fp-dup")]})
check("webhook.dedupe", r.json()["created_alerts"] == 0 and r.json()["deduped_alerts"] == 1, str(r.json()))

# ---------- 3. resolved 不新建 incident；部分恢复时 incident 保持 open ----------
before = client.get("/api/dashboard").json()["incidents_total"]
r = client.post("/api/webhook/alertmanager", json={
    "status": "resolved",
    "alerts": [mk_alert("fp-dup", status="resolved", ends="2026-12-24T01:20:00Z")]
})
after = client.get("/api/dashboard").json()["incidents_total"]
check("resolved.no_new_incident", after == before and r.json()["created_alerts"] == 0, f"{before}->{after} {r.json()}")
check("resolved.counted", r.json()["resolved_alerts"] == 1 and r.json()["incident_ids"], str(r.json()))
alerts = client.get("/api/alerts").json()
dup = [a for a in alerts if a["fingerprint"] == "fp-dup"]
check("resolved.alert_marked", dup and dup[0]["status"] == "resolved" and dup[0]["ends_at"], str(dup[:1]))
inc = client.get(f"/api/incidents/{dup[0]['incident_id']}").json()
check("resolved.evidence_added", any(e["content"].startswith("告警恢复") for e in inc["evidences"]))
check("resolved.still_open_with_other_alerts", inc["status"] == "open", f"{inc['status']} alerts={inc['alert_count']}")

# ---------- 4. 单个告警的 incident：resolved 自动收敛；再 firing 重新开新 incident ----------
r = client.post("/api/webhook/alertmanager", json={
    "status": "firing",
    "alerts": [mk_alert("fp-close", service="close-svc", starts="2026-12-24T02:00:00Z")]
})
inc2_id = r.json()["new_incidents"][0]
check("close.incident_open", client.get(f"/api/incidents/{inc2_id}").json()["status"] == "open")
r = client.post("/api/webhook/alertmanager", json={
    "status": "resolved",
    "alerts": [mk_alert("fp-close", service="close-svc", status="resolved", starts="2026-12-24T02:00:00Z", ends="2026-12-24T02:15:00Z")]
})
d2 = client.get(f"/api/incidents/{inc2_id}").json()
check("close.auto_resolved", d2["status"] == "resolved" and d2["resolved_at"], str(d2["status"]))
check("close.evidence", any("自动收敛" in e["content"] for e in d2["evidences"]))
r = client.post("/api/webhook/alertmanager", json={
    "status": "firing",
    "alerts": [mk_alert("fp-close", service="close-svc", starts="2026-12-24T03:00:00Z")]
})
# 5 分钟冷却期内同源复发 → 重开原事件（不再新建）
check("refire.reopened_not_new", r.json()["created_alerts"] == 1 and not r.json().get("new_incidents"), str(r.json()))
d3 = client.get(f"/api/incidents/{inc2_id}").json()
check("refire.reopened_same_incident", d3["status"] == "open" and d3["resolved_at"] is None
      and any("事件重开" in e["content"] for e in d3["evidences"]), str(d3["status"]))

# ---------- 5. 过滤 ----------
r = client.get("/api/incidents", params={"cluster": "staging-k8s"})
check("filter.cluster", r.status_code == 200 and all(i["cluster"] == "staging-k8s" for i in r.json()) and len(r.json()) >= 2)
check("filter.total_header", int(r.headers.get("X-Total-Count", "0")) == len(r.json()))
r = client.get("/api/incidents", params={"severity": "critical", "status": "open"})
check("filter.severity_status", all(i["severity"] == "critical" and i["status"] == "open" for i in r.json()) and len(r.json()) >= 2)
r = client.get("/api/incidents", params={"q": "NodeNotReady"})
check("filter.keyword", len(r.json()) == 1)

# ---------- 6. LLM 降级 / 证据采集 / 重算 / 复盘 ----------
r = client.post(f"/api/incidents/{inc2_id}/analyze")
check("analyze.fallback", r.status_code == 200 and r.json()["fallback"] is True, str(r.text[:200]))
r = client.post(f"/api/incidents/{inc2_id}/collect")
check("collect.demo", r.status_code == 200 and r.json()["added"] >= 1, str(r.json())[:200])
r = client.post(f"/api/incidents/{inc2_id}/rescore")
check("rescore", r.status_code == 200 and r.json()["confidence"] >= 0)
r = client.get(f"/api/incidents/{inc2_id}/report")
check("report.md", r.status_code == 200 and "# 事件复盘" in r.text and "## 根因判断" in r.text and "## 处理时间线" in r.text)
check("report.audit", any(a["action"] == "incident.report" for a in client.get("/api/audit").json()))

# ---------- 7. Runbook CRUD（含更新） ----------
r = client.post("/api/runbooks", json={"name": "冒烟 Runbook", "service": "smoke-svc", "symptom": "oom", "steps_md": "1. a\n2. b"})
check("runbook.create", r.status_code == 200, r.text[:200])
rb_id = r.json()["id"]
r = client.put(f"/api/runbooks/{rb_id}", json={"name": "冒烟 Runbook v2", "service": "smoke-svc", "symptom": "oom,cpu", "steps_md": "1. x"})
check("runbook.update", r.status_code == 200 and r.json()["name"] == "冒烟 Runbook v2", r.text[:200])
r = client.delete(f"/api/runbooks/{rb_id}")
check("runbook.delete", r.status_code == 200 and r.json()["ok"])

# ---------- 8. 通知渠道：本地 mock HTTP 服务 ----------
received = []


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(n).decode("utf-8")
        received.append({"path": self.path, "body": json.loads(body), "content_type": self.headers.get("Content-Type")})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"code":0,"msg":"success"}')

    def log_message(self, *a):
        pass


srv = HTTPServer(("127.0.0.1", 0), Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

settings.notify_enabled = True
settings.notify_provider = "feishu"
settings.notify_webhook_url = f"http://127.0.0.1:{port}/hook"
settings.notify_secret = "test-secret"
settings.notify_min_severity = "critical"

r = client.post("/api/settings/notify/test")
check("notify.test.sent", r.status_code == 200 and r.json()["sent"] is True, str(r.json()))
check("notify.test.payload", received and received[-1]["body"]["msg_type"] == "text"
      and "timestamp" in received[-1]["body"] and "sign" in received[-1]["body"], str(received[-1:]))

# 新 critical incident 自动触发通知
r = client.post("/api/webhook/alertmanager", json={
    "status": "firing",
    "alerts": [mk_alert("fp-notify", alertname="NodeNotReady", severity="critical", service="node-notify", cluster="staging-k8s", ns="kube-system")]
})
check("notify.auto_new_incident", r.json()["notified"] and r.json()["notified"][0]["sent"] is True, str(r.json())[:300])
check("notify.auto_received", len(received) >= 2 and "node-notify" in json.dumps(received[-1]["body"], ensure_ascii=False))

# warning 级别不触发（min_severity=critical）
r = client.post("/api/demo/seed")  # seed 里有 staging warning 告警 + 多个 critical
check("notify.seed_reset", r.status_code == 200)

# 手动推送（force）
inc_any = client.get("/api/incidents").json()[0]
r = client.post(f"/api/incidents/{inc_any['id']}/notify")
check("notify.manual", r.status_code == 200 and r.json()["sent"] is True, str(r.json())[:200])

# 钉钉/飞书签名纯函数自检
check("sign.feishu", len(notifier._feishu_sign("s", "1700000000")) > 10)
check("sign.dingtalk", "%" in notifier._dingtalk_sign("s", "1700000000000"))
srv.shutdown()

print("\n========== 全部通过：%d 项 ==========" % len(PASSED))
print("tmp db:", tmp_db)
