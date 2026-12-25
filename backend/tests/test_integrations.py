"""多监控源 Webhook 适配器测试：python3 tests/test_integrations.py"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-integ-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402

settings.incident_reopen_cooldown_minutes = 0  # 本套测试按旧语义：恢复后再 firing 新建事件
client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# ---------- 1. Zabbix ----------
zbx_fire = {
    "source": "zabbix", "eventid": "10001", "triggerid": "555", "event_value": 1,
    "host": "web-01", "hostgroup": "prod-web", "trigger": "High CPU load",
    "severity": "High", "item_value": "95.2", "clock": 1766000000,
    "tags": '[{"tag":"service","value":"checkout-api"},{"tag":"cluster","value":"prod-k8s"}]',
}
r = client.post("/api/webhooks/zabbix", json=zbx_fire)
res = r.json()
check("zabbix.create", r.status_code == 200 and res["created_alerts"] == 1 and len(res["new_incidents"]) == 1, r.text[:300])
inc_id = res["new_incidents"][0]
d = client.get(f"/api/incidents/{inc_id}").json()
a = d["alerts"][0]
check("zabbix.alert_source", a["source"] == "zabbix", str(a.get("source")))
check("zabbix.mapping", a["service"] == "checkout-api" and a["cluster"] == "prod-k8s" and a["severity"] == "critical", str(a))
check("zabbix.tags_parsed", a["instance"] == "web-01" and a["alertname"] == "High CPU load", str(a)[:200])
# 重复推送幂等
r = client.post("/api/webhooks/zabbix", json=zbx_fire)
check("zabbix.dedupe", r.json()["deduped_alerts"] == 1 and r.json()["created_alerts"] == 0, r.text[:200])
# 恢复事件（eventid 不同但 triggerid/host 相同 → 指纹稳定）
zbx_ok = dict(zbx_fire, eventid="10002", event_value=0)
r = client.post("/api/webhooks/zabbix", json=zbx_ok)
res = r.json()
check("zabbix.resolved", res["resolved_alerts"] == 1, r.text[:300])
d = client.get(f"/api/incidents/{inc_id}").json()
check("zabbix.incident_closed", d["status"] == "resolved", d["status"])

# priority 数字映射 + problems.get 批量结构
zbx_prio = {"problems": [{
    "eventid": "20001", "triggerid": "777", "event_value": 1, "name": "Disk full",
    "priority": 2, "hosts": [{"name": "db-01"}], "tags": [{"tag": "service", "value": "mysql"}],
}]}
r = client.post("/api/webhooks/zabbix", json=zbx_prio)
res = r.json()
check("zabbix.priority_warn", r.status_code == 200 and res["created_alerts"] == 1, r.text[:200])
d = client.get(f"/api/incidents/{res['new_incidents'][0]}").json()
check("zabbix.priority_severity", d["alerts"][0]["severity"] == "warning", d["alerts"][0]["severity"])
# 缺字段 → 400
r = client.post("/api/webhooks/zabbix", json={"host": "x"})
check("zabbix.invalid_400", r.status_code == 400, r.text[:200])

# ---------- 2. Grafana ----------
g_fire = {
    "receiver": "grafana", "status": "firing",
    "alerts": [{
        "status": "firing",
        "labels": {"alertname": "GrafanaHighLatency", "severity": "warning", "service": "order-api", "cluster": "staging-k8s", "instance": "pod-a"},
        "annotations": {"summary": "P99 latency > 2s", "description": "p99=2.4s"},
        "startsAt": "2026-12-24T01:00:00Z", "fingerprint": "gf-1",
    }],
}
r = client.post("/api/webhooks/grafana", json=g_fire)
res = r.json()
check("grafana.create", r.status_code == 200 and res["created_alerts"] == 1, r.text[:300])
gid = res["new_incidents"][0]
g_ok = {"status": "resolved", "alerts": [{
    "status": "resolved",
    "labels": {"alertname": "GrafanaHighLatency", "severity": "warning", "service": "order-api", "cluster": "staging-k8s", "instance": "pod-a"},
    "annotations": {"summary": "P99 latency > 2s"}, "fingerprint": "gf-1",
}]}
r = client.post("/api/webhooks/grafana", json=g_ok)
check("grafana.resolved", r.json()["resolved_alerts"] == 1 and client.get(f"/api/incidents/{gid}").json()["status"] == "resolved", r.text[:200])
# alertname 缺失时回退 annotations.title / alert_rule_uid
g_fallback = {"status": "firing", "alerts": [{
    "status": "firing",
    "labels": {"alert_rule_uid": "rule-abc", "service": "payment-api", "cluster": "prod-k8s"},
    "annotations": {"title": "Payment error rate high"}, "fingerprint": "gf-2",
}]}
r = client.post("/api/webhooks/grafana", json=g_fallback)
res = r.json()
check("grafana.alertname_fallback", res["created_alerts"] == 1 and "Payment error rate high" in client.get(f"/api/incidents/{res['new_incidents'][0]}").json()["title"], r.text[:200])

# ---------- 3. 阿里云 CloudMonitor ----------
ali_fire = {
    "product": "ECS", "metricName": "cpu_total", "namespace": "acs_ecs_dashboard",
    "ruleName": "ecs-cpu-high", "alertName": "ECSCpuHigh", "instanceName": "i-bp1abc",
    "curValue": "95.5", "expression": "Average(cpu_total) > 90", "alertState": "ALERT",
    "level": 1, "region": "cn-shanghai", "timestamp": 1766000000000,
    "dimensions": {"instanceId": "i-bp1abc"},
}
r = client.post("/api/webhooks/aliyun", json=ali_fire)
res = r.json()
check("aliyun.create", r.status_code == 200 and res["created_alerts"] == 1, r.text[:300])
aid = res["new_incidents"][0]
d = client.get(f"/api/incidents/{aid}").json()
a = d["alerts"][0]
check("aliyun.mapping", a["service"] == "ECS" and a["cluster"] == "aliyun-cn-shanghai" and a["severity"] == "critical", str({k: a[k] for k in ("service", "cluster", "severity")}))
ali_ok = dict(ali_fire, alertState="OK", timestamp=1766000300000)
r = client.post("/api/webhooks/aliyun", json=ali_ok)
check("aliyun.resolved", r.json()["resolved_alerts"] == 1 and client.get(f"/api/incidents/{aid}").json()["status"] == "resolved", r.text[:200])
# level 3 → info
ali_info = dict(ali_fire, alertName="ECSInfoEvent", level=3, instanceName="i-other")
r = client.post("/api/webhooks/aliyun", json=ali_info)
check("aliyun.level_info", r.json()["created_alerts"] == 1 and client.get(f"/api/incidents/{r.json()['new_incidents'][0]}").json()["alerts"][0]["severity"] == "info", r.text[:200])

# ---------- 4. generic ----------
gen = {"alertname": "CertExpiringSoon", "severity": "critical", "service": "edge-gateway",
       "cluster": "prod-k8s", "status": "firing", "summary": "cert expires in 5 days", "source": "uptime"}
r = client.post("/api/webhooks/generic", json=gen)
res = r.json()
check("generic.create", r.status_code == 200 and res["created_alerts"] == 1, r.text[:300])
d = client.get(f"/api/incidents/{res['new_incidents'][0]}").json()
a = d["alerts"][0]
check("generic.source", a["source"] == "generic" and a["severity"] == "critical", str({k: a[k] for k in ("source", "severity")}))
r = client.post("/api/webhooks/generic", json=dict(gen, status="resolved"))
check("generic.resolved", r.json()["resolved_alerts"] == 1, r.text[:200])
# alerts 列表形式
r = client.post("/api/webhooks/generic", json={"alerts": [{"status": "firing", "labels": {"alertname": "GenListAlert", "service": "s", "cluster": "c"}}]})
check("generic.alerts_list", r.status_code == 200 and r.json()["created_alerts"] == 1, r.text[:200])
# 缺字段 400
r = client.post("/api/webhooks/generic", json={"foo": "bar"})
check("generic.invalid_400", r.status_code == 400, r.text[:200])

# ---------- 5. 未知源 + 密钥校验 ----------
r = client.post("/api/webhooks/datadog", json={})
check("unknown_source_404", r.status_code == 404, r.text[:200])
settings.webhook_secret = "int-secret"
r = client.post("/api/webhooks/generic", json=gen)
check("secret.missing_401", r.status_code == 401, r.text[:200])
r = client.post("/api/webhooks/generic", json=gen, headers={"X-Webhook-Token": "int-secret"})
check("secret.ok_200", r.status_code in (200, 200), r.text[:200])
settings.webhook_secret = ""

# ---------- 6. 审计写入 ----------
acts = [a["action"] for a in client.get("/api/audit?limit=200").json()]
check("audit.webhook_source", "webhook.zabbix" in acts and "webhook.aliyun" in acts and "webhook.grafana" in acts, str(sorted(set(acts)))[:300])

# ---------- 7. 入站日志与统计 ----------
r = client.post("/api/webhook/alertmanager", json={"alerts": [{"status": "firing", "labels": {"alertname": "AMLogTest", "service": "svc-am", "cluster": "c1"}}]})
check("am.endpoint_ok", r.status_code == 200 and r.json()["created_alerts"] == 1, r.text[:200])
stats = client.get("/api/webhooks/inbound?days=7").json()
by = {x["source"]: x for x in stats["sources"]}
check("inbound.sources_listed", {"alertmanager", "zabbix", "grafana", "aliyun", "generic"} <= set(by.keys()), str(sorted(by)))
check("inbound.zabbix_counts", by["zabbix"]["total"] >= 4 and by["zabbix"]["today"] >= 1 and by["zabbix"]["errors"] >= 1, str(by["zabbix"]))
check("inbound.generic_errors", by["generic"]["errors"] >= 1 and by["generic"]["total"] >= 3, str(by["generic"]))
check("inbound.last_result", "created=" in by["zabbix"]["last_result"] or "invalid" in by["zabbix"]["last_result"], str(by["zabbix"]))
check("inbound.alertmanager_logged", by["alertmanager"]["total"] >= 1 and by["alertmanager"]["last_status"] == "ok", str(by["alertmanager"]))
check("inbound.secret_flag", stats["secret_configured"] is False)
# 泄露防护：raw_json 只存截断的摘要，不回显在统计接口里
check("inbound.no_raw_exposed", "raw_json" not in str(stats))

print("\n========== 多监控源接入全部通过：%d 项 ==========" % len(PASSED))
