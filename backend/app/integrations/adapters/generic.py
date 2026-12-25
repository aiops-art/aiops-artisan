"""通用适配器：可直接接收扁平结构或 Alertmanager 风格的 alerts 列表。

两种写法：
  1) {"alerts":[{"labels":{...},"annotations":{...},"status":"firing"}]}  （同 Alertmanager）
  2) {"alertname":"x","severity":"critical","service":"a","cluster":"b","status":"firing","summary":"...","source":"ci"}
"""
from app.integrations.adapters import alertmanager
from app.integrations.base import NormalizedAlert, norm_severity, norm_status, to_dt


def parse(payload: dict) -> list[NormalizedAlert]:
    if isinstance(payload.get("alerts"), list):
        return alertmanager.parse(payload)
    if not payload.get("alertname"):
        raise ValueError("generic payload requires alertname (or alerts list)")
    alertname = str(payload.get("alertname"))
    source = str(payload.get("source") or "generic")
    labels = {
        "alertname": alertname,
        "service": str(payload.get("service") or alertname),
        "cluster": str(payload.get("cluster") or "default"),
        "severity": norm_severity(payload.get("severity")),
        "source": source,
    }
    if payload.get("instance"):
        labels["instance"] = str(payload.get("instance"))
    return [NormalizedAlert(
        alertname=alertname,
        status=norm_status(payload.get("status"), "firing"),
        severity=norm_severity(payload.get("severity")),
        service=str(payload.get("service") or alertname),
        cluster=str(payload.get("cluster") or "default"),
        namespace=str(payload.get("namespace") or "default"),
        instance=str(payload.get("instance") or ""),
        summary=str(payload.get("summary") or ""),
        description=str(payload.get("description") or ""),
        starts_at=to_dt(payload.get("starts_at") or payload.get("startsAt")),
        ends_at=to_dt(payload.get("ends_at") or payload.get("endsAt")),
        fingerprint=payload.get("fingerprint"),
        labels=labels,
        raw=payload,
    )]
