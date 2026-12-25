"""平台自身指标（Prometheus 文本格式）：/metrics 抓取。"""
import os
import time
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import (
    AIReport, Alert, Incident, InboundWebhookLog, NotificationChannel, RemediationPlan,
)

_STARTED_AT = time.time()


def _esc(v: str) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render(db: Session) -> str:
    lines: list[str] = []

    def add(name: str, help_text: str, typ: str, samples: list[tuple[str, float]]) -> None:
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {typ}")
        for labels, val in samples:
            lines.append(f"{name}{labels} {val}")

    add("aiops_uptime_seconds", "Process uptime in seconds", "gauge", [("", round(time.time() - _STARTED_AT, 1))])

    inc_rows = db.query(Incident.status, func.count(Incident.id)).group_by(Incident.status).all()
    add("aiops_incidents_total", "Incidents by status", "gauge",
        [(f'{{status="{_esc(s)}"}}', n) for s, n in inc_rows])

    alert_rows = (db.query(Alert.source, Alert.status, func.count(Alert.id))
                  .group_by(Alert.source, Alert.status).all())
    add("aiops_alerts_total", "Alerts by source and status", "gauge",
        [(f'{{source="{_esc(src)}",status="{_esc(st)}"}}', n) for src, st, n in alert_rows])

    hook_rows = (db.query(InboundWebhookLog.source, InboundWebhookLog.status, func.count(InboundWebhookLog.id))
                 .group_by(InboundWebhookLog.source, InboundWebhookLog.status).all())
    add("aiops_inbound_webhooks_total", "Inbound webhook calls by source and status", "counter",
        [(f'{{source="{_esc(src)}",status="{_esc(st)}"}}', n) for src, st, n in hook_rows])

    plan_rows = db.query(RemediationPlan.status, func.count(RemediationPlan.id)).group_by(RemediationPlan.status).all()
    add("aiops_remediation_plans_total", "Remediation plans by status", "gauge",
        [(f'{{status="{_esc(s)}"}}', n) for s, n in plan_rows])

    add("aiops_ai_reports_total", "AI reports stored", "gauge",
        [("", db.query(func.count(AIReport.id)).scalar() or 0)])

    try:
        ch_enabled = db.query(func.count(NotificationChannel.id)).filter(NotificationChannel.enabled.is_(True)).scalar() or 0
    except Exception:
        ch_enabled = 0
    legacy = 1 if (settings.notify_enabled and settings.notify_webhook_url and not ch_enabled) else 0
    add("aiops_notify_channels_enabled", "Enabled notification channels (DB + legacy env)", "gauge",
        [("", ch_enabled + legacy)])

    from app.services import zabbix_service
    zp = zabbix_service.LAST_POLL
    add("aiops_zabbix_poll_timestamp", "Last Zabbix poll unix timestamp (0 = never)", "gauge",
        [("", zp.get("last_ts", 0))])
    add("aiops_zabbix_poll_errors_total", "Zabbix poll errors since start", "counter",
        [("", zp.get("errors", 0))])

    db_size = 0
    if settings.database_url.startswith("sqlite"):
        path = settings.database_url.split("sqlite:///", 1)[-1]
        try:
            db_size = os.path.getsize(path)
        except OSError:
            db_size = 0
    add("aiops_db_size_bytes", "SQLite database file size in bytes", "gauge", [("", db_size)])

    from sqlalchemy import text as _text
    try:
        db.execute(_text("SELECT 1"))
        healthy = 1
    except Exception:
        healthy = 0
    add("aiops_db_healthy", "Database reachability (1=ok)", "gauge", [("", healthy)])

    try:
        mem = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, _, rest = line.partition(":")
            mem[k] = float(rest.strip().split()[0])
        avail = mem.get("MemAvailable", 0) * 1024
        add("aiops_host_mem_available_bytes", "Host available memory in bytes", "gauge", [("", avail)])
    except Exception:
        pass

    try:
        st = os.statvfs("/")
        free = st.f_bavail * st.f_frsize
        add("aiops_host_disk_free_bytes", "Host root filesystem free bytes", "gauge", [("", free)])
    except Exception:
        pass

    lines.append("")
    return "\n".join(lines)
