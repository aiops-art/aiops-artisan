"""Zabbix 适配器（Webhook 媒介脚本 或 problems.get 轮询载荷均可）。

推荐 Zabbix 媒介脚本提交字段：
  eventid / triggerid / event_value(1=problem,0=recovery) / host / hostgroup /
  trigger / severity / tags(JSON 字符串或数组) / item_value / clock / url
"""
import json

from app.integrations.base import NormalizedAlert, norm_severity, norm_status, to_dt

PRIORITY_MAP = {"0": "info", "1": "info", "2": "warning", "3": "warning", "4": "critical", "5": "critical"}


def _tags(raw) -> dict:
    out = {}
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return out
        try:
            raw = json.loads(raw)
        except ValueError:
            return out
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        for t in raw:
            if isinstance(t, dict):
                k = t.get("tag") or t.get("name") or t.get("key")
                v = t.get("value", "")
                if k:
                    out[str(k).lower()] = str(v)
    return out


def _severity(p: dict, tags: dict) -> str:
    if tags.get("severity"):
        return norm_severity(tags["severity"])
    for key in ("priority", "severity"):
        v = p.get(key)
        if v is None:
            continue
        sv = str(v).strip()
        if sv in PRIORITY_MAP:  # Zabbix 0-5 数值级别（problem.get 的 severity 也是数字）
            return PRIORITY_MAP[sv]
        return norm_severity(sv)
    return "warning"


def _status(p: dict) -> str:
    if "event_value" in p and p["event_value"] is not None:
        return "resolved" if str(p["event_value"]).strip() in ("0", "0.0", "false", "False") else "firing"
    if p.get("status") is not None:
        return norm_status(p.get("status"))
    if p.get("value") is not None:
        return "resolved" if str(p.get("value")).strip() in ("0", "0.0") else "firing"
    return "firing"


def parse(payload: dict) -> list[NormalizedAlert]:
    # 兼容 problems.get 的批量结构：{"problems":[...]} 或单个对象
    items = payload.get("problems") if isinstance(payload.get("problems"), list) else [payload]
    out: list[NormalizedAlert] = []
    for p in items:
        if not isinstance(p, dict):
            continue
        tags = _tags(p.get("tags") or p.get("TAGS"))
        hosts = p.get("hosts") or []
        host = p.get("host") or p.get("host_name") or (hosts[0].get("name") if hosts and isinstance(hosts[0], dict) else "") or p.get("hostid", "")
        trigger = p.get("trigger") or p.get("name") or p.get("description") or ""
        if not trigger:
            raise ValueError("zabbix payload missing trigger/name")
        hostgroup = p.get("hostgroup") or (tags.get("hostgroup") or tags.get("group") or "")
        triggerid = str(p.get("triggerid") or p.get("trigger_id") or p.get("objectid") or "")
        eventid = str(p.get("eventid") or p.get("event_id") or "")
        fp = p.get("fingerprint") or (f"zbx-{triggerid or trigger}-{host}" if (triggerid or host) else None)
        service = tags.get("service") or tags.get("app") or (hostgroup or "zabbix")
        cluster = tags.get("cluster") or "default"
        value = p.get("item_value") or p.get("lastvalue") or ""
        summary = f"{trigger}" + (f" = {value}" if value not in (None, "") else "") + (f" @ {host}" if host else "")
        desc = p.get("description") or p.get("expression") or p.get("opdata") or ""
        labels = {
            "alertname": trigger, "service": service, "cluster": cluster, "severity": _severity(p, tags),
            "host": str(host), "hostgroup": str(hostgroup), "triggerid": triggerid, "eventid": eventid,
            "source": "zabbix",
        }
        labels.update({k: v for k, v in tags.items() if k not in labels})
        out.append(NormalizedAlert(
            alertname=trigger,
            status=_status(p),
            severity=_severity(p, tags),
            service=service,
            cluster=cluster,
            namespace=p.get("namespace") or tags.get("namespace") or "default",
            instance=str(host or value or ""),
            summary=summary,
            description=str(desc or ""),
            starts_at=to_dt(p.get("clock") or p.get("starts_at") or p.get("timestamp")),
            ends_at=to_dt(p.get("clock") or p.get("ends_at")) if _status(p) == "resolved" else None,
            fingerprint=fp,
            labels=labels,
            raw=p,
        ))
    return out
