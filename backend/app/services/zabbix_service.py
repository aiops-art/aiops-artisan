"""Zabbix API 拉模式：problem.get 轮询入库 + 主机监控项证据采集。"""
import json

import httpx

from app.core.config import settings

# 供 /metrics 暴露的最近轮询状态
LAST_POLL = {"last_ts": 0, "errors": 0}


def is_configured() -> bool:
    return bool(settings.zabbix_api_url and (settings.zabbix_api_token or (settings.zabbix_api_user and settings.zabbix_api_password)))


def _endpoint() -> str:
    url = (settings.zabbix_api_url or "").rstrip("/")
    return url if url.endswith("api_jsonrpc.php") else url + "/api_jsonrpc.php"


def _rpc(method: str, params: dict, auth_token: str | None = None):
    """调用 Zabbix JSON-RPC；返回 result。测试可 monkeypatch 本函数。"""
    headers = {"Content-Type": "application/json-rpc"}
    token = auth_token or settings.zabbix_api_token
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload = {"jsonrpc": "2.0", "method": method, "params": params, "id": 1}
    with httpx.Client(timeout=settings.zabbix_api_timeout) as client:
        r = client.post(_endpoint(), json=payload, headers=headers)
        r.raise_for_status()
        data = r.json()
    if "error" in data:
        raise RuntimeError(f"zabbix api error: {data['error'].get('data') or data['error'].get('message')}")
    return data.get("result")


def _auth_token() -> str | None:
    if settings.zabbix_api_token:
        return settings.zabbix_api_token
    return _rpc("user.login", {"user": settings.zabbix_api_user, "password": settings.zabbix_api_password})


def fetch_problems() -> list[dict]:
    return _rpc("problem.get", {
        "output": "extend",
        "selectHosts": ["hostid", "name"],
        "selectTags": "extend",
        "recent": False,
    }, auth_token=_auth_token()) or []


def fetch_host_items(host: str, limit: int = 5) -> list[dict]:
    """证据采集：取主机最近有值的监控项（lastvalue）。"""
    token = _auth_token()
    hosts = _rpc("host.get", {"output": ["hostid", "host", "name"], "filter": {"host": host}}, auth_token=token)
    if not hosts:
        hosts = _rpc("host.get", {"output": ["hostid", "host", "name"], "search": {"name": host}}, auth_token=token)
    if not hosts:
        return []
    hid = hosts[0].get("hostid")
    items = _rpc("item.get", {
        "output": ["itemid", "key_", "name", "lastvalue", "units", "lastclock"],
        "hostids": hid,
        "filter": {"state": 0},
        "sortfield": "lastclock",
        "sortorder": "DESC",
        "limit": limit,
    }, auth_token=token) or []
    return [i for i in items if i.get("lastvalue") not in (None, "")]


def poll_once(db) -> dict:
    """拉取 problem.get → 转 NormalizedAlert 入库；消失的问题合成 resolved 事件。"""
    try:
        return _poll_once(db)
    except Exception:
        LAST_POLL["errors"] = LAST_POLL.get("errors", 0) + 1
        raise


def _poll_once(db) -> dict:
    from app.integrations.adapters import zabbix as zbx_adapter
    from app.integrations.base import NormalizedAlert
    from app.models.models import Alert, InboundWebhookLog
    from app.services.incident_engine import ingest_normalized_alerts

    problems = fetch_problems()
    payload_items = []
    for p in problems:
        hosts = p.get("hosts") or []
        host = hosts[0].get("name") if hosts and isinstance(hosts[0], dict) else ""
        payload_items.append({
            **p,
            "triggerid": str(p.get("objectid") or p.get("triggerid") or ""),
            "trigger": p.get("name") or "Zabbix problem",
            "host": host,
            "event_value": 1,
            "clock": p.get("clock") or p.get("lastchange"),
        })
    firing = zbx_adapter.parse({"problems": payload_items}) if payload_items else []
    current_fps = {it.fingerprint for it in firing if it.fingerprint}

    open_alerts = db.query(Alert).filter(Alert.source == "zabbix", Alert.status == "firing").all()
    resolved: list[NormalizedAlert] = []
    for a in open_alerts:
        if a.fingerprint in current_fps:
            continue
        labels = {}
        try:
            labels = json.loads(a.labels_json or "{}")
        except ValueError:
            pass
        resolved.append(NormalizedAlert(
            alertname=a.alertname, status="resolved", severity=a.severity, service=a.service,
            cluster=a.cluster, namespace=a.namespace, instance=a.instance,
            summary="Zabbix problem recovered (poll)", labels=labels, fingerprint=a.fingerprint,
            raw={"poll": "resolved_synthetic"},
        ))
    items = firing + resolved
    if not items:
        LAST_POLL["last_ts"] = int(__import__("time").time())
        return {"source": "zabbix", "polled": len(problems), "created_alerts": 0, "deduped_alerts": 0,
                "resolved_alerts": 0, "new_incidents": [], "incident_ids": []}
    res = ingest_normalized_alerts(db, "zabbix", items)
    LAST_POLL["last_ts"] = int(__import__("time").time())
    summary = f"polled={len(problems)} created={res['created_alerts']} deduped={res['deduped_alerts']} resolved={res['resolved_alerts']}"
    try:
        db.add(InboundWebhookLog(source="zabbix", status="ok", result=summary[:255], raw_json="{}"))
        db.commit()
    except Exception:
        db.rollback()
    return {"source": "zabbix", "polled": len(problems), **res}
