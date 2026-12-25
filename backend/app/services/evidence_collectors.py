import httpx

from app.core.config import settings


def _prometheus_metrics(incident: dict) -> list[str]:
    service = incident.get("service", "")
    url = settings.prometheus_url.rstrip("/")
    out = []
    queries = [
        ("container_memory_working_set_bytes", f'sum(container_memory_working_set_bytes{{service="{service}"}})'),
        ("cpu_throttling", f'sum(rate(container_cpu_cfs_throttled_seconds_total{{service="{service}"}}[5m]))'),
    ]
    with httpx.Client(timeout=settings.collector_timeout) as client:
        for name, expr in queries:
            try:
                r = client.get(url + "/api/v1/query", params={"query": expr})
                r.raise_for_status()
                data = r.json().get("data", {}).get("result", [])
                if data:
                    out.append(f"Prometheus {name}: {data[0].get('value')}")
            except Exception as e:
                out.append(f"Prometheus {name} 采集失败: {e}")
    return out


def _loki_logs(incident: dict) -> list[str]:
    service = incident.get("service", "")
    url = settings.loki_url.rstrip("/")
    query = f'{{service="{service}"}} |= "error"'
    with httpx.Client(timeout=settings.collector_timeout) as client:
        try:
            r = client.get(url + "/loki/api/v1/query_range", params={"query": query, "limit": 5})
            r.raise_for_status()
            streams = r.json().get("data", {}).get("result", [])
            lines = []
            for s in streams[:2]:
                for _, line in s.get("values", [])[:3]:
                    lines.append("Loki: " + line[:300])
            return lines or ["Loki: 无匹配错误日志"]
        except Exception as e:
            return [f"Loki 采集失败: {e}"]


def _k8s_events(incident: dict) -> list[str]:
    ns = incident.get("namespace", "default")
    url = settings.k8s_api_url.rstrip("/")
    headers = {"Authorization": f"Bearer {settings.k8s_token}"} if settings.k8s_token else {}
    with httpx.Client(timeout=settings.collector_timeout) as client:
        try:
            r = client.get(f"{url}/api/v1/namespaces/{ns}/events", headers=headers)
            r.raise_for_status()
            items = r.json().get("items", [])
            return [
                f"K8s Event: {i.get('reason','')} {i.get('message','')[:220]}"
                for i in items[:5]
            ] or ["K8s: 无近期事件"]
        except Exception as e:
            return [f"K8s 采集失败: {e}"]


def _zabbix_evidence(incident: dict) -> list[str]:
    """Zabbix 证据：按告警的 host(instance) 取最近有值的监控项。"""
    from app.services import zabbix_service
    host = ""
    for a in incident.get("alerts") or []:
        if a.get("source") == "zabbix" and a.get("instance"):
            host = a.get("instance")
            break
    if not host:
        return []
    try:
        items = zabbix_service.fetch_host_items(host, limit=5)
    except Exception as e:
        return [f"Zabbix 采集失败: {e}"]
    out = []
    for it in items:
        name = it.get("name") or it.get("key_") or "item"
        out.append(f"Zabbix {name}: {it.get('lastvalue')} {it.get('units') or ''}".strip())
    return out or [f"Zabbix: 主机 {host} 暂无有效监控项"]


def _demo_evidence(incident: dict) -> list[str]:
    return [
        f"Demo Metric: {incident.get('service')} 内存 92%，较 10 分钟前 +18%",
        f"Demo Log: 2026-12-23T08:04:12Z ERROR OOMKilled / container restarted",
        "Demo K8s Event: Killing container with exit code 137 (OOMKilled)",
    ]


def collect_evidence(incident: dict) -> list[dict]:
    results: list[dict] = []
    collectors = []
    if settings.prometheus_url:
        collectors.append(("metric", "prometheus", _prometheus_metrics))
    if settings.loki_url:
        collectors.append(("log", "loki", _loki_logs))
    if settings.k8s_api_url:
        collectors.append(("k8s", "kubernetes", _k8s_events))
    from app.services import zabbix_service
    if zabbix_service.is_configured():
        collectors.append(("metric", "zabbix", _zabbix_evidence))
    if not collectors and settings.collector_demo:
        collectors.append(("metric", "demo-collector", _demo_evidence))

    for typ, source, fn in collectors:
        for line in fn(incident):
            results.append({"type": typ, "source": source, "content": line})
    return results


def collectors_status() -> dict:
    from app.services import zabbix_service
    has = bool(settings.prometheus_url or settings.loki_url or settings.k8s_api_url or zabbix_service.is_configured())
    return {
        "prometheus": bool(settings.prometheus_url),
        "loki": bool(settings.loki_url),
        "kubernetes": bool(settings.k8s_api_url),
        "zabbix": zabbix_service.is_configured(),
        "demo": bool(settings.collector_demo and not has),
    }
