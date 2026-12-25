"""安全态势：平台安全基线自检 + 安全类告警统计 + TLS 证书巡检（可选联网）。"""
import re
import socket
import ssl
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import Alert, Asset, Incident, SecuritySnapshot

SECURITY_KEYWORDS = re.compile(
    r"(certificate|cert\b|tls|ssl|expire|unauthor|intrusion|attack|brute|waf|ddos|firewall|"
    r"permission|denied|secret|token|vuln|cve|mining|malware|ransom|security|hack|scan)",
    re.I,
)


def _check(cid: str, category: str, title: str, status: str, detail: str, suggestion: str = "") -> dict:
    return {"id": cid, "category": category, "title": title, "status": status,
            "detail": detail, "suggestion": suggestion}


def platform_checks(db: Session) -> list[dict]:
    checks: list[dict] = []

    # 1) 鉴权
    if settings.auth_enabled and settings.api_token:
        checks.append(_check("auth", "鉴权", "API Token 鉴权", "pass", "AUTH_ENABLED=true 且 API_TOKEN 已设置"))
    elif settings.auth_enabled and not settings.api_token:
        checks.append(_check("auth", "鉴权", "API Token 鉴权", "fail",
                             "AUTH_ENABLED=true 但 API_TOKEN 为空，所有写接口都会 401",
                             "在 .env 设置 API_TOKEN"))
    else:
        checks.append(_check("auth", "鉴权", "API Token 鉴权", "warn",
                             "鉴权关闭：写接口对任何访问者开放（内网 demo 可接受）",
                             "生产开启 AUTH_ENABLED=true + API_TOKEN"))

    # 2) CORS
    origins = [o.strip() for o in (settings.cors_origins or "").split(",") if o.strip()]
    if "*" in origins:
        checks.append(_check("cors", "网络访问", "CORS 来源限制", "fail", "CORS 允许全部来源 (*)", "收敛 CORS_ORIGINS 到具体域名"))
    elif any(("localhost" in o or "127.0.0.1" in o) for o in origins):
        checks.append(_check("cors", "网络访问", "CORS 来源限制", "warn",
                             f"CORS_ORIGINS 包含本地地址：{', '.join(origins[:4])}", "生产环境改为正式域名"))
    else:
        checks.append(_check("cors", "网络访问", "CORS 来源限制", "pass", f"已限制为 {len(origins)} 个来源"))

    # 3) 通知渠道
    if settings.notify_enabled and settings.notify_webhook_url:
        if settings.notify_secret:
            checks.append(_check("notify", "通知", "通知渠道与加签", "pass", "Webhook 已配置且开启 HMAC 加签"))
        else:
            checks.append(_check("notify", "通知", "通知渠道与加签", "warn",
                                 "Webhook 已配置但未开启加签（NOTIFY_SECRET 为空）", "飞书/钉钉机器人建议开启加签"))
    else:
        checks.append(_check("notify", "通知", "通知渠道", "warn", "通知渠道未启用（NOTIFY_ENABLED / URL 未配置）",
                             "配置 NOTIFY_* 后新事件与恢复自动推送"))

    # 4) LLM / 数据外发
    if settings.llm_enabled:
        if settings.llm_api_key:
            checks.append(_check("llm", "数据外发", "LLM 调用配置", "pass",
                                 f"LLM 已启用（{settings.llm_provider} / {settings.llm_model}）且配置了 API Key"))
        else:
            checks.append(_check("llm", "数据外发", "LLM 调用配置", "warn",
                                 "LLM 已启用但未配置 API Key（本地 Ollama 可忽略）", "确认模型地址为本地或可信服务"))
    else:
        checks.append(_check("llm", "数据外发", "LLM 调用配置", "pass",
                             "LLM 未启用：报告自动模板降级，无数据外发"))

    # 5) 自愈执行边界
    if settings.remediation_mode == "executable":
        checks.append(_check("remediation", "自愈边界", "自愈执行模式", "warn",
                             "L1 受控执行已开启：计划可经审批后由外部通道执行",
                             "确认审批人、执行通道（外部）与回滚预案"))
    else:
        checks.append(_check("remediation", "自愈边界", "自愈执行模式", "pass",
                             "L0 建议模式：平台不执行任何写操作"))

    # 6) 资产数据来源
    mock_assets = db.query(Asset).filter(Asset.discovered_by_source == "mock-scanner").count()
    if mock_assets:
        checks.append(_check("asset_source", "数据可信度", "资产数据来源", "warn",
                             f"{mock_assets} 个资产来自 mock 扫描器（演示数据）", "生产接入真实云 API 扫描器"))
    else:
        checks.append(_check("asset_source", "数据可信度", "资产数据来源", "pass", "未发现 mock 来源资产"))

    # 7) 平台默认口令/示例配置
    if settings.app_name and "Artisan" in settings.app_name and settings.auth_enabled:
        checks.append(_check("exposure", "暴露面", "管理接口暴露", "pass", "鉴权开启后写接口需 Token"))
    # 6) 入站 Webhook 来源校验
    if settings.webhook_secret:
        checks.append(_check("webhook", "接入安全", "Alertmanager Webhook 密钥", "pass",
                             "WEBHOOK_SECRET 已配置，入站请求需带 X-Webhook-Token 头"))
    else:
        checks.append(_check("webhook", "接入安全", "Alertmanager Webhook 密钥", "warn",
                             "未配置 WEBHOOK_SECRET：任何来源均可 POST 告警",
                             "在 .env 设置 WEBHOOK_SECRET，并在 Alertmanager http_config 携带 X-Webhook-Token"))

    return checks


def tls_checks() -> list[dict]:
    targets = [t.strip() for t in (settings.security_tls_targets or "").split(",") if t.strip()]
    out: list[dict] = []
    for t in targets:
        if ":" in t:
            host, port_s = t.rsplit(":", 1)
            try:
                port = int(port_s)
            except ValueError:
                host, port = t, 443
        else:
            host, port = t, 443
        try:
            ctx = ssl.create_default_context()
            with socket.create_connection((host, port), timeout=3) as sock:
                with ctx.wrap_socket(sock, server_hostname=host) as ss:
                    cert = ss.getpeercert()
            not_after = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z")
            days_left = (not_after - datetime.utcnow()).days
            status = "fail" if days_left < 0 else ("warn" if days_left <= 30 else "pass")
            out.append({"target": t, "status": status, "days_left": days_left,
                        "not_after": not_after.isoformat(),
                        "detail": f"证书剩余 {days_left} 天" + ("（已过期）" if days_left < 0 else "")})
        except Exception as e:
            out.append({"target": t, "status": "fail", "days_left": None, "not_after": None,
                        "detail": f"TLS 检查失败：{e}"})
    return out


def _match(text: str) -> bool:
    return bool(SECURITY_KEYWORDS.search(text or ""))


def security_alerts(db: Session, days: int = 7) -> dict:
    days = max(1, min(days, 90))
    since = datetime.utcnow() - timedelta(days=days)
    hits = []
    for a in db.query(Alert).filter(Alert.created_at >= since).all():
        text = " ".join([a.alertname or "", a.summary or "", a.description or ""])
        if _match(text):
            hits.append({
                "id": a.id, "alertname": a.alertname, "service": a.service, "cluster": a.cluster,
                "severity": a.severity, "status": a.status,
                "summary": (a.summary or a.description or "")[:160],
                "created_at": a.created_at.isoformat() if a.created_at else None,
            })
    incidents = 0
    for inc in db.query(Incident).filter(Incident.started_at >= since).all():
        if _match(" ".join([inc.title or "", inc.root_cause or "", inc.summary or ""])):
            incidents += 1
    hits.sort(key=lambda x: x["created_at"] or "", reverse=True)
    return {"total": len(hits), "incidents": incidents, "items": hits[:50]}


def posture(db: Session, days: int = 7) -> dict:
    checks = platform_checks(db)
    tls = tls_checks()
    tls_configured = bool((settings.security_tls_targets or "").strip())
    sec_alerts = security_alerts(db, days=days)

    all_statuses = [c["status"] for c in checks] + [t["status"] for t in tls]
    summary = {"pass": all_statuses.count("pass"), "warn": all_statuses.count("warn"), "fail": all_statuses.count("fail")}
    score = max(0, min(100, 100 - summary["warn"] * 8 - summary["fail"] * 20))
    _record_snapshot(db, score, summary)
    return {
        "score": score,
        "summary": summary,
        "checks": checks,
        "tls_configured": tls_configured,
        "tls": tls,
        "security_alerts": sec_alerts,
        "window_days": days,
        "generated_at": datetime.utcnow().isoformat(),
    }


def _record_snapshot(db: Session, score: int, summary: dict) -> None:
    """1 小时内的重复计算合并到最近一条快照，避免刷页面产生噪声点。"""
    now = datetime.utcnow()
    last = db.query(SecuritySnapshot).order_by(SecuritySnapshot.created_at.desc()).first()
    if last and (now - last.created_at).total_seconds() < 3600:
        last.score = score
        last.pass_count = summary["pass"]
        last.warn_count = summary["warn"]
        last.fail_count = summary["fail"]
        last.created_at = now
    else:
        db.add(SecuritySnapshot(score=score, pass_count=summary["pass"],
                                warn_count=summary["warn"], fail_count=summary["fail"], created_at=now))
    db.commit()


def history(db: Session, days: int = 30) -> dict:
    days = max(1, min(days, 90))
    cutoff = datetime.utcnow() - timedelta(days=days)
    rows = (db.query(SecuritySnapshot).filter(SecuritySnapshot.created_at >= cutoff)
            .order_by(SecuritySnapshot.created_at.asc()).all())
    return {
        "window_days": days,
        "points": [
            {"ts": r.created_at.isoformat(), "score": r.score, "pass": r.pass_count,
             "warn": r.warn_count, "fail": r.fail_count}
            for r in rows
        ],
    }
