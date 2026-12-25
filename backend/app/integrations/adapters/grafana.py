"""Grafana Alerting（Unified Alerting Contact point = webhook）适配器。

Grafana 的 webhook payload 与 Alertmanager 高度同构：
  {receiver, status, alerts:[{status, labels, annotations, startsAt, endsAt, fingerprint, values}], commonLabels, commonAnnotations}
差异点：alertname 多数在 labels.alertname，缺失时回退 annotations.title / labels.alert_rule_uid。
"""
from app.integrations.adapters import alertmanager
from app.integrations.base import NormalizedAlert


def parse(payload: dict) -> list[NormalizedAlert]:
    items = alertmanager.parse(payload)
    for it in items:
        ann = (it.raw or {}).get("annotations") or {}
        if not it.alertname or it.alertname == "unknown":
            it.alertname = (
                str(ann.get("title") or "").strip()
                or str(it.labels.get("alert_rule_uid") or it.labels.get("rule_uid") or "")
                or "grafana-alert"
            )
            it.labels["alertname"] = it.alertname
        if it.service in ("unknown", "", it.alertname):
            # Grafana 常把业务标签放在 annotations 或 labels 中，service 缺失时退回 alertname 更可读
            it.service = it.labels.get("service") or it.labels.get("job") or it.alertname
        it.labels.setdefault("source", "grafana")
    return items
