"""通知多渠道 + 路由 + /metrics 测试：python3 tests/test_channels.py"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-ch-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.services import notifier  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


sent = []


def fake_send_payload(prov, url, secret, title, text):
    sent.append({"prov": prov, "url": url, "secret": secret, "title": title, "text": text})
    return {"sent": True, "provider": prov, "response": {"code": 0}}


notifier._send_payload = fake_send_payload

# ---------- 1. 渠道 CRUD ----------
r = client.post("/api/notify/channels", json={"name": "bad", "provider": "sms", "webhook_url": "http://x"})
check("ch.bad_provider_400", r.status_code == 400, r.text[:200])
r = client.post("/api/notify/channels", json={"name": "bad", "provider": "feishu", "webhook_url": "ftp://x"})
check("ch.bad_url_400", r.status_code == 400, r.text[:200])

c1 = client.post("/api/notify/channels", json={
    "name": "checkout-飞书", "provider": "feishu", "webhook_url": "https://open.feishu.cn/hook/c1",
    "secret": "s1", "min_severity": "critical", "services": "checkout-api", "events": "firing,resolved",
}).json()
c2 = client.post("/api/notify/channels", json={
    "name": "prod-企微", "provider": "wecom", "webhook_url": "https://qyapi.weixin.qq.com/hook/c2",
    "min_severity": "warning", "clusters": "prod-k8s", "events": "firing,resolved,risk_approval",
}).json()
c3 = client.post("/api/notify/channels", json={
    "name": "staging-钉钉", "provider": "dingtalk", "webhook_url": "https://oapi.dingtalk.com/hook/c3",
    "min_severity": "info", "clusters": "staging-k8s", "events": "firing", "enabled": False,
}).json()
lst = client.get("/api/notify/channels").json()
check("ch.created", len(lst["channels"]) == 3 and lst["channels"][0]["secret_configured"] is True, str(lst)[:300])
check("ch.secret_hidden", "s1" not in str(lst), str(lst)[:200])

# ---------- 2. 路由：critical checkout-api@prod-k8s → c1(飞书,含resolved) + c2(企微) ----------
sent.clear()
r = client.post("/api/webhook/alertmanager", json={"alerts": [{
    "status": "firing",
    "labels": {"alertname": "HighMemoryUsage", "severity": "critical", "service": "checkout-api", "cluster": "prod-k8s"},
    "annotations": {"summary": "mem 95%"},
}]})
res = r.json()
notified = res.get("notified") or []
check("ch.notify_sent", r.status_code == 200 and notified and notified[0].get("sent") is True, str(res)[:300])
urls = sorted(x["url"] for x in sent)
check("ch.routed_two", urls == ["https://open.feishu.cn/hook/c1", "https://qyapi.weixin.qq.com/hook/c2"], str(urls))
feishu_msg = [x for x in sent if "feishu" in x["url"]][0]
check("ch.secret_passed", feishu_msg["secret"] == "s1" and "🚨" in feishu_msg["title"], str(feishu_msg)[:200])
check("ch.disabled_skipped", all("c3" not in x["url"] for x in sent))
check("ch.multi_recorded", "channels" in notified[0] and len(notified[0]["channels"]) == 2, str(notified[0])[:300])

# info@staging → 不满足 c1(critical/checkout) / c2(prod) / c3(disabled) → 无渠道
sent.clear()
r = client.post("/api/webhook/alertmanager", json={"alerts": [{
    "status": "firing",
    "labels": {"alertname": "LowInfo", "severity": "info", "service": "other-svc", "cluster": "staging-k8s"},
}]})
notified = r.json().get("notified") or []
check("ch.no_match", sent == [] and notified and notified[0].get("sent") is False and "no matching channel" in (notified[0].get("reason") or ""), str(notified)[:300])

# resolved 只发 events 含 resolved 的渠道（c1, c2）
sent.clear()
r = client.post("/api/webhook/alertmanager", json={"alerts": [{
    "status": "resolved",
    "labels": {"alertname": "HighMemoryUsage", "severity": "critical", "service": "checkout-api", "cluster": "prod-k8s"},
    "annotations": {"summary": "recovered"},
}]})
check("ch.resolved_routed", sorted(x["url"] for x in sent) == ["https://open.feishu.cn/hook/c1", "https://qyapi.weixin.qq.com/hook/c2"], str(sent)[:200])

# ---------- 3. 风险审批事件：只发 events 含 risk_approval 的渠道（c2） ----------
sent.clear()
from app.core.db import SessionLocal  # noqa: E402
db = SessionLocal()
res = notifier.notify_risk_approval(
    {"id": 99, "title": "测试计划", "incident_id": 1, "mode": "executable"},
    [{"seq": 1, "risk": "high", "action_name": "drain_node", "target": "prod-k8s/node", "reason": "r"}],
    "http://x/approve", "http://x/reject", db=db,
)
db.close()
check("ch.risk_approval_routed", res.get("sent") is True and [x["url"] for x in sent] == ["https://qyapi.weixin.qq.com/hook/c2"], str(sent)[:200])

# ---------- 4. 测试发送 / 更新 / 删除 ----------
sent.clear()
r = client.post(f"/api/notify/channels/{c1['id']}/test")
check("ch.test_send", r.status_code == 200 and r.json().get("sent") is True and sent and "测试" in sent[0]["title"], r.text[:200])
r = client.put(f"/api/notify/channels/{c3['id']}", json={
    "name": "staging-钉钉", "provider": "dingtalk", "webhook_url": "https://oapi.dingtalk.com/hook/c3",
    "min_severity": "info", "clusters": "staging-k8s", "events": "firing", "enabled": True,
})
check("ch.enabled_update", r.status_code == 200 and r.json()["enabled"] is True, r.text[:200])
r = client.delete(f"/api/notify/channels/{c3['id']}")
check("ch.delete", r.status_code == 200 and len(client.get("/api/notify/channels").json()["channels"]) == 2)

# ---------- 5. /metrics ----------
r = client.get("/metrics")
body = r.text
check("metrics.status_200", r.status_code == 200 and "text/plain" in r.headers.get("content-type", ""), r.headers.get("content-type", ""))
for name in ["aiops_uptime_seconds", "aiops_incidents_total", "aiops_alerts_total", "aiops_inbound_webhooks_total",
             "aiops_remediation_plans_total", "aiops_notify_channels_enabled", "aiops_db_size_bytes",
             "aiops_zabbix_poll_timestamp", "aiops_zabbix_poll_errors_total"]:
    check("metrics." + name, name in body, name)
check("metrics.channels_value", "aiops_notify_channels_enabled 2" in body, [l for l in body.splitlines() if "notify_channels" in l][:2])
check("metrics.alerts_labeled", 'aiops_alerts_total{source="alertmanager"' in body, body[:300])

print("\n========== 通知渠道 /metrics 全部通过：%d 项 ==========" % len(PASSED))
