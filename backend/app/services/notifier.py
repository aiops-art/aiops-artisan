import base64
import hashlib
import hmac
import time
import urllib.parse

import httpx

from app.core.config import settings

SEVERITY_RANK = {"critical": 3, "error": 3, "warning": 2, "info": 1, "unknown": 0}
PROVIDERS = {"feishu", "lark", "dingtalk", "wecom", "slack", "webhook", "generic"}


def provider_name() -> str:
    p = (settings.notify_provider or "webhook").lower()
    if p == "lark":
        return "feishu"
    if p == "generic":
        return "webhook"
    return p if p in PROVIDERS else "webhook"


def is_available() -> bool:
    return bool(settings.notify_enabled and settings.notify_webhook_url)


def _feishu_sign(secret: str, timestamp: str) -> str:
    """飞书自定义机器人加签：HMAC-SHA256(key=timestamp+"\\n"+secret, msg="")"""
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _dingtalk_sign(secret: str, timestamp_ms: str) -> str:
    """钉钉自定义机器人加签：HMAC-SHA256(key=secret, msg=timestamp_ms+"\\n"+secret)"""
    string_to_sign = f"{timestamp_ms}\n{secret}"
    digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest))


def _build_payload(provider: str, title: str, text: str) -> tuple[dict, dict]:
    if provider == "feishu":
        return {"msg_type": "text", "content": {"text": f"{title}\n{text}"}}, {}
    if provider == "dingtalk":
        return {"msgtype": "text", "text": {"content": f"{title}\n{text}"}}, {}
    if provider == "wecom":
        # 企业微信群机器人（markdown 消息）
        return {"msgtype": "markdown", "markdown": {"content": f"**{title}**\n{text}"}}, {}
    if provider == "slack":
        return {"text": f"*{title}*\n{text}"}, {}
    return {"title": title, "text": text}, {}


def _norm_provider(p: str | None) -> str:
    prov = (p or "webhook").lower()
    if prov == "lark":
        return "feishu"
    if prov == "generic":
        return "webhook"
    return prov if prov in PROVIDERS else "webhook"


def _send_payload(prov: str, url: str, secret: str, title: str, text: str) -> dict:
    """向指定渠道发送一条文本/markdown 消息（飞书/钉钉/企微/slack/webhook）。"""
    prov = _norm_provider(prov)
    params: dict = {}
    body, _ = _build_payload(prov, title, text)
    if secret:
        if prov == "feishu":
            ts = str(int(time.time()))
            body.update({"timestamp": ts, "sign": _feishu_sign(secret, ts)})
        elif prov == "dingtalk":
            ts_ms = str(int(time.time() * 1000))
            params = {"timestamp": ts_ms, "sign": _dingtalk_sign(secret, ts_ms)}
    try:
        with httpx.Client(timeout=settings.notify_timeout) as client:
            r = client.post(url, json=body, params=params or None)
            r.raise_for_status()
            data = {}
            try:
                data = r.json()
            except Exception:
                data = {"raw": r.text[:200]}
        if isinstance(data, dict):
            code = data.get("code", data.get("errcode", data.get("StatusCode", 0)))
            if code not in (0, None, "0"):
                return {"sent": False, "provider": prov, "reason": f"api error: {data}", "response": data}
        return {"sent": True, "provider": prov, "response": data}
    except Exception as e:
        return {"sent": False, "provider": prov, "reason": str(e)}


def send_message(title: str, text: str, severity: str | None = None, force: bool = False) -> dict:
    """按 .env 单渠道配置发送（兼容旧配置 / 无 DB 渠道时的兜底）。"""
    if not settings.notify_enabled:
        return {"sent": False, "provider": provider_name(), "reason": "notify disabled"}
    if not settings.notify_webhook_url:
        return {"sent": False, "provider": provider_name(), "reason": "notify webhook url not configured"}
    if not force and severity is not None:
        if SEVERITY_RANK.get(severity.lower(), 0) < SEVERITY_RANK.get(settings.notify_min_severity.lower(), 3):
            return {"sent": False, "provider": provider_name(), "reason": "below min severity"}
    return _send_payload(provider_name(), settings.notify_webhook_url, settings.notify_secret, title, text)


def send_via_channel(ch, title: str, text: str) -> dict:
    """按 NotificationChannel 行发送。"""
    res = _send_payload(ch.provider, ch.webhook_url, ch.secret, title, text)
    return {**res, "channel_id": ch.id, "channel": ch.name}


def _multi_send(db, title: str, text: str, *, severity: str | None, cluster: str | None,
                service: str | None, event: str, force: bool) -> dict | None:
    """DB 渠道存在时按路由发送；返回 None 表示没有 DB 渠道（调用方走 legacy 单渠道兜底）。"""
    from app.services import notify_channels
    if not notify_channels.has_channels(db):
        return None
    chans = notify_channels.match_channels(db, severity=severity, cluster=cluster, service=service, event=event)
    if not chans:
        return {"sent": False, "provider": "none", "reason": "no matching channel", "channels": []}
    results = [send_via_channel(ch, title, text) for ch in chans]
    sent_any = any(r.get("sent") for r in results)
    failed = [r for r in results if not r.get("sent")]
    return {
        "sent": sent_any,
        "provider": ",".join(sorted({str(r.get("provider")) for r in results})),
        "channels": [r.get("channel") for r in results],
        "results": results,
        "reason": None if sent_any else (failed[0].get("reason") if failed else "no channel sent"),
    }

def incident_text(incident: dict, event: str = "firing") -> tuple[str, str]:
    """把 incident 拼成通知标题与正文。incident 为 dict。"""
    sev = (incident.get("severity") or "warning").upper()
    if event == "resolved":
        title = f"[AIOps Artisan] ✅ 已恢复 {incident.get('service')} / {incident.get('title')}"
    else:
        title = f"[AIOps Artisan] 🚨 [{sev}] {incident.get('service')} 告警聚合"
    lines = [
        f"事件: {incident.get('title')}",
        f"服务: {incident.get('service')} | 集群: {incident.get('cluster')} | 命名空间: {incident.get('namespace')}",
        f"告警数: {incident.get('alert_count')} | 置信度: {incident.get('confidence')}%",
        f"根因: {incident.get('root_cause') or '待确认'}",
    ]
    if incident.get("summary"):
        lines.append(f"摘要: {incident.get('summary')}")
    if incident.get("suggestion"):
        first = str(incident.get("suggestion")).strip().splitlines()[0]
        lines.append(f"建议: {first}")
    return title, "\n".join(lines)


def notify_incident(incident: dict, event: str = "firing", force: bool = False, db=None) -> dict:
    title, text = incident_text(incident, event)
    if event != "resolved" and incident.get("id"):
        try:
            from app.services import im_service
            links = im_service.build_links(int(incident["id"]))
            text += ("\n\n快捷操作（签名链接，24 小时内有效，需在确认页填写操作人）：\n"
                     f"确认认领: {links['ack_url']}\n标记解决: {links['resolve_url']}")
        except Exception:
            pass
    if db is not None:
        multi = _multi_send(db, title, text, severity=incident.get("severity"), cluster=incident.get("cluster"),
                            service=incident.get("service"), event=event, force=force)
        if multi is not None:
            return multi
    return send_message(title, text, severity=incident.get("severity"), force=force)


def notify_risk_approval(plan: dict, actions: list[dict], approve_url: str, reject_url: str,
                         ttl_minutes: int = 30, db=None) -> dict:
    """高危自愈动作人工审批通知：带签名的通过/驳回链接（飞书/钉钉/企微/slack/webhook 通用文本）。"""
    lines = [
        f"计划: #{plan.get('id')} {plan.get('title') or ''}",
        f"关联事件: #{plan.get('incident_id') or '-'} | 模式: {plan.get('mode')}",
        "高危动作（需人工确认后方可执行）:",
    ]
    for a in actions:
        lines.append(f"  {a.get('seq')}. [{a.get('risk', '').upper()}] {a.get('action_name')} · 目标 {a.get('target')}")
        if a.get("reason"):
            lines.append(f"     理由: {a.get('reason')}")
    lines += [
        "",
        f"通过: {approve_url}",
        f"驳回: {reject_url}",
        f"链接 {ttl_minutes} 分钟内有效，由平台 HMAC 签名，转发即可审批。",
    ]
    title = f"[AIOps Artisan] ⚠️ 高危自愈动作待审批：计划 #{plan.get('id')}"
    text = "\n".join(lines)
    if db is not None:
        multi = _multi_send(db, title, text, severity="critical", cluster=None, service=None,
                            event="risk_approval", force=True)
        if multi is not None:
            return multi
    return send_message(title, text, force=True)


def notify_text(db, title: str, text: str, *, event: str = "firing", severity: str = "critical", force: bool = True) -> dict:
    """通用文本通知：有 DB 渠道按渠道路由，否则回落 .env 单渠道。"""
    if db is not None:
        multi = _multi_send(db, title, text, severity=severity, cluster=None, service=None, event=event, force=force)
        if multi is not None:
            return multi
    return send_message(title, text, severity=severity, force=force)
