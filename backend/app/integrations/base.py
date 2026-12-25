"""统一告警模型：各监控平台 adapter 把原始 payload 映射成 NormalizedAlert，下游链路完全复用。"""
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class NormalizedAlert:
    alertname: str
    status: str = "firing"          # firing | resolved
    severity: str = "warning"       # critical | warning | info
    service: str = "unknown"
    cluster: str = "default"
    namespace: str = "default"
    instance: str = ""
    summary: str = ""
    description: str = ""
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    fingerprint: str | None = None
    labels: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


def norm_severity(v, default: str = "warning") -> str:
    """把各平台严重级别统一为 critical / warning / info。"""
    s = str(v if v is not None else "").strip().lower()
    if not s:
        return default
    table = {
        "critical": "critical", "disaster": "critical", "high": "critical", "fatal": "critical",
        "error": "critical", "major": "critical", "p1": "critical", "sev1": "critical", "1": "critical",
        "warning": "warning", "warn": "warning", "average": "warning", "medium": "warning",
        "p2": "warning", "sev2": "warning", "2": "warning",
        "info": "info", "information": "info", "low": "info", "not classified": "info", "ok": "info",
        "p3": "info", "p4": "info", "3": "info", "4": "info", "5": "info", "0": "info",
    }
    if s in table:
        return table[s]
    if "crit" in s or "disaster" in s or "fatal" in s:
        return "critical"
    if "warn" in s or "aver" in s:
        return "warning"
    if "info" in s or "low" in s or "notic" in s:
        return "info"
    return default


def norm_status(v, default: str = "firing") -> str:
    """把各平台的状态统一为 firing / resolved。"""
    s = str(v if v is not None else "").strip().lower()
    if s in ("resolved", "ok", "recovery", "recovered", "close", "closed", "0", "false", "up", "normal"):
        return "resolved"
    if s in ("firing", "problem", "alert", "alerting", "triggered", "1", "true", "down", "critical"):
        return "firing"
    return default


def to_dt(v) -> datetime | None:
    """ISO 字符串 / epoch 秒或毫秒 → UTC-naive datetime。"""
    if v is None or v == "":
        return None
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).replace(tzinfo=None) if v.tzinfo else v
    if isinstance(v, (int, float)) or (isinstance(v, str) and v.strip().replace(".", "", 1).isdigit()):
        n = float(v)
        if n > 1e12:  # 毫秒
            n = n / 1000.0
        return datetime.fromtimestamp(n, tz=timezone.utc).replace(tzinfo=None)
    s = str(v).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt
