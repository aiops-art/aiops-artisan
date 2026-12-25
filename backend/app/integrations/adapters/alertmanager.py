"""Alertmanager / Prometheus 系适配器（原生格式，同时被 Grafana 复用）。"""
from app.integrations.base import NormalizedAlert, norm_severity, to_dt


def _pick(labels: dict, keys: list[str], default: str = "") -> str:
    for k in keys:
        if labels.get(k):
            return str(labels[k])
    return default


def _item(common_labels: dict, common_annotations: dict, default_status: str, item: dict) -> NormalizedAlert:
    labels = dict(common_labels or {})
    labels.update(item.get("labels") or {})
    ann = dict(common_annotations or {})
    ann.update(item.get("annotations") or {})
    alertname = labels.get("alertname") or labels.get("alert_name") or "unknown"
    instance = labels.get("instance", labels.get("pod", labels.get("node", "")))
    labels.setdefault("alertname", alertname)
    return NormalizedAlert(
        alertname=alertname,
        status=(item.get("status") or default_status or "firing").lower(),
        severity=norm_severity(_pick(labels, ["severity"], "warning")),
        service=_pick(labels, ["service", "app", "job"], "unknown") if _pick(labels, ["service", "app", "job"]) else label_service(alertname, labels),
        cluster=_pick(labels, ["cluster", "cluster_name"], "default"),
        namespace=_pick(labels, ["namespace", "k8s_namespace"], "default"),
        instance=instance,
        summary=ann.get("summary") or ann.get("message") or "",
        description=ann.get("description") or "",
        starts_at=to_dt(item.get("startsAt")),
        ends_at=to_dt(item.get("endsAt")) if item.get("endsAt") else None,
        fingerprint=item.get("fingerprint"),
        labels=labels,
        raw=item,
    )


def label_service(alertname: str, labels: dict) -> str:
    return labels.get("service") or labels.get("app") or labels.get("job") or alertname or "unknown"


def parse(payload: dict) -> list[NormalizedAlert]:
    common_labels = payload.get("commonLabels") or {}
    common_ann = payload.get("commonAnnotations") or {}
    default_status = payload.get("status") or "firing"
    out = []
    for item in payload.get("alerts") or []:
        out.append(_item(common_labels, common_ann, default_status, item))
    return out


def parse_model(payload) -> list[NormalizedAlert]:
    """从 AlertmanagerWebhook pydantic 模型转换（保持 ingest_alertmanager 行为不变）。"""
    common_labels = payload.commonLabels or {}
    common_ann = payload.commonAnnotations or {}
    default_status = payload.status or "firing"
    out = []
    for item in payload.alerts:
        out.append(_item(common_labels, common_ann, default_status, item.model_dump(mode="json")))
    return out
