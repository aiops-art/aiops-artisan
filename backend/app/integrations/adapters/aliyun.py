"""阿里云 CloudMonitor 报警回调（Webhook）适配器。

典型字段：
  product / metricName / namespace / ruleName / alertName / instanceName /
  curValue / expression / alertState(ALERT|OK) / level(1|2|3|4 或 critical|warn|info) /
  region / dimensions / timestamp(毫秒) / duration
"""
from app.integrations.base import NormalizedAlert, norm_severity, norm_status, to_dt

LEVEL_MAP = {"1": "critical", "2": "warning", "3": "info", "4": "info"}


def _severity(p: dict) -> str:
    lv = p.get("level")
    if lv is not None:
        m = LEVEL_MAP.get(str(lv).strip().lower())
        if m:
            return m
    return norm_severity(p.get("severity") or p.get("alertLevel"), "warning")


def _status(p: dict) -> str:
    st = p.get("alertState") or p.get("state") or p.get("status") or "ALERT"
    return norm_status(st, "firing")


def parse(payload: dict) -> list[NormalizedAlert]:
    items = payload.get("alarms") if isinstance(payload.get("alarms"), list) else [payload]
    out: list[NormalizedAlert] = []
    for p in items:
        if not isinstance(p, dict):
            continue
        alertname = p.get("alertName") or p.get("ruleName") or p.get("metricName") or ""
        if not alertname:
            raise ValueError("aliyun payload missing alertName/ruleName/metricName")
        dims = p.get("dimensions") or {}
        if isinstance(dims, str):
            dims = {"_raw": dims}
        instance = p.get("instanceName") or dims.get("instanceId") or dims.get("_raw") or p.get("instanceId") or ""
        region = p.get("region") or p.get("regionId") or ""
        service = p.get("product") or p.get("namespace") or "aliyun"
        cluster = p.get("cluster") or (f"aliyun-{region}" if region else "aliyun")
        cur = p.get("curValue") or p.get("value") or ""
        summary = f"{alertname}" + (f" = {cur}" if cur not in (None, "") else "") + (f" @ {instance}" if instance else "")
        labels = {
            "alertname": alertname, "service": service, "cluster": cluster, "severity": _severity(p),
            "instance": str(instance), "region": region, "product": str(p.get("product") or ""),
            "metricName": str(p.get("metricName") or ""), "source": "aliyun",
        }
        out.append(NormalizedAlert(
            alertname=alertname,
            status=_status(p),
            severity=_severity(p),
            service=service,
            cluster=cluster,
            namespace=p.get("namespace") or "default",
            instance=str(instance),
            summary=summary,
            description=str(p.get("expression") or p.get("message") or ""),
            starts_at=to_dt(p.get("timestamp") or p.get("alertTime") or p.get("time")),
            ends_at=to_dt(p.get("timestamp") or p.get("alertTime")) if _status(p) == "resolved" else None,
            fingerprint=p.get("fingerprint"),
            labels=labels,
            raw=p,
        ))
    return out
