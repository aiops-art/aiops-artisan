"""AI 报告服务：资产健康巡检报告 / 事件故障复盘报告（LLM + 模板降级双路径）。

设计原则：
- LLM 只在判断与文字输出节点介入；不可用/失败/输出不可解析 → 自动模板降级（fallback=True，零 token）
- 报告统一落库 ai_reports（含结构化 structured + Markdown content_md），可追溯
- 不臆造数据：LLM 的输入全部来自平台现有资产/事件/证据/变更数据
"""
import json
import re
import time
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.asset_constants import METRIC_THRESHOLDS
from app.models.models import AIReport, Asset, Incident
from app.services import asset_service
from app.services.change_service import find_recent_changes
from app.services.incident_engine import incident_to_dict
from app.services.llm_adapter import chat, is_available as llm_available

ASSET_REPORT_SYSTEM = (
    "你是资深云基础设施运维专家。基于给定的资产、指标、告警数据输出中文巡检报告。"
    "只输出 JSON 对象，字段：health_score(0-100 整数)、summary(字符串)、"
    "risk_items(数组，元素含 asset_id/severity/metric/value/issue/suggestion)、"
    "recommendations(字符串数组)、content_md(完整 Markdown 报告)。"
    "不得臆造不存在的资产或指标；数据不足时在 summary 中说明。"
)

INCIDENT_REPORT_SYSTEM = (
    "你是资深 SRE，负责做故障复盘。基于给定的事件、告警、证据链、近期变更、相似事件输出复盘结果。"
    "【输出格式】必须且只输出一个合法 JSON 对象，不要输出任何解释文字、不要使用 markdown 代码块围栏。"
    "JSON 必须包含以下键：title(字符串)、impact(影响面,字符串)、root_cause_ai(根因判断,字符串，说明置信度与不确定性)、"
    "change_correlation(字符串)、response_review(处置评价,字符串：好的/可改进的)、"
    "action_items(数组，元素为 {title, priority: high|medium|low, type: prevention|detection|response})。"
    "可选 content_md(字符串, Markdown 复盘正文)；不确定的字段给简短字符串，禁止编造时间线或指标。"
)


# ---------------- 通用工具 ----------------

def _now_iso() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")


def parse_json_object(text: str | None) -> dict | None:
    """从 LLM 文本中提取 JSON 对象（容忍 ```json 代码块与前后废话）。"""
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    # 代码块围栏（可能夹在文字中间）
    for m in re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", t, re.S):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            obj = json.loads(t[i:j + 1])
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None
    return None


def _llm_json(system: str, user: str, required_keys: set[str]) -> tuple[dict | None, str]:
    """调用 LLM 并要求返回 JSON；失败自动重试一次（追加严格格式提醒）。失败返回 (None, reason)。"""
    if not llm_available():
        return None, "LLM disabled"
    reason = "LLM call failed"
    for attempt in range(2):
        prompt = user if attempt == 0 else (
            user + "\n\n【重要】上一次输出不符合要求（" + reason + "）。"
            "请只输出一个严格 JSON 对象，不要 markdown、不要解释文字，必须包含键："
            + ", ".join(sorted(required_keys))
        )
        res = chat(system, prompt)
        if not res.get("ok") or not res.get("text"):
            reason = str(res.get("reason", "LLM call failed"))
            continue
        obj = parse_json_object(res.get("text"))
        if not obj:
            reason = "LLM output not valid JSON"
            continue
        missing = required_keys - set(obj.keys())
        if missing:
            reason = f"LLM JSON missing keys: {sorted(missing)}"
            continue
        return obj, "ok"
    return None, reason


# ---------------- 模块一：AI 报告（资产健康巡检） ----------------

def _asset_risk_items(db: Session, assets: list[Asset]) -> tuple[list[dict], list[str], int]:
    risk_items: list[dict] = []
    capacity_notes: list[str] = []
    stopped = 0
    for a in assets:
        m = asset_service._latest_metrics(db, a.id)
        if a.status != "Running":
            stopped += 1
            capacity_notes.append(f"{a.name} 状态为 {a.status}，建议确认是否为僵尸资源")
            risk_items.append({
                "asset_id": a.id, "severity": "warning", "metric": "status",
                "value": 0, "issue": f"资产状态 {a.status}",
                "suggestion": "确认是否可下线或重启恢复",
            })
        for k, v in m.items():
            th = METRIC_THRESHOLDS.get(k)
            if th and v >= th[0]:
                risk_items.append({
                    "asset_id": a.id, "severity": th[1], "metric": k,
                    "value": v, "issue": f"{k} 指标 {v} 超过阈值 {th[0]}",
                    "suggestion": _suggest_by_metric(k),
                })
    order = {"critical": 0, "warning": 1, "info": 2}
    risk_items.sort(key=lambda x: order.get(x["severity"], 3))
    crit = sum(1 for x in risk_items if x["severity"] == "critical")
    warn = sum(1 for x in risk_items if x["severity"] == "warning")
    score = max(0, min(100, 100 - crit * 10 - warn * 4 - stopped * 2))
    return risk_items, capacity_notes, score


def _suggest_by_metric(k: str) -> str:
    return {
        "cpu": "排查热点请求/慢查询，评估扩容或限流",
        "mem": "排查内存泄漏，评估扩容或调整 limit",
        "disk": "清理日志/临时文件，或扩容卷",
        "usage": "评估清理或扩容存储",
        "bandwidth": "查看流量突增来源，评估带宽升级或限流",
    }.get(k, "结合监控趋势与变更记录确认原因")


def _render_asset_markdown(structured: dict, asset_count: int, alert_summary: dict, fallback_note: str = "") -> str:
    lines = [
        "## 云资产健康巡检报告",
        "",
        f"- 生成时间：{_now_iso()}",
        f"- 分析资产数：{asset_count}",
        f"- 健康分：**{structured.get('health_score', '-')} / 100**",
        f"- 告警概况：critical={alert_summary.get('critical', 0)}，warning={alert_summary.get('warning', 0)}，正常={alert_summary.get('ok', 0)}",
        "",
        "### 摘要",
        structured.get("summary") or "-",
        "",
        "### 风险清单",
    ]
    risks = structured.get("risk_items") or []
    if risks:
        for r in risks[:20]:
            lines.append(f"- [{r.get('severity', 'info')}] {r.get('asset_id')} · {r.get('issue', '')} → {r.get('suggestion', '')}")
    else:
        lines.append("- 未发现超阈值指标或异常状态资产")
    notes = structured.get("capacity_notes") or []
    if notes:
        lines += ["", "### 容量 / 资源提示"] + [f"- {n}" for n in notes]
    recs = structured.get("recommendations") or []
    if recs:
        lines += ["", "### 优化建议"] + [f"{i + 1}. {r}" for i, r in enumerate(recs)]
    if fallback_note:
        lines += ["", f"*{fallback_note}*"]
    return "\n".join(lines)


def generate_asset_health(db: Session, asset_ids: list[str] | None = None, prompt: str | None = None) -> dict:
    t0 = time.time()
    query = db.query(Asset)
    if asset_ids:
        query = query.filter(Asset.id.in_(asset_ids))
    assets = query.limit(60).all()
    if not assets:
        structured = {
            "health_score": 0, "summary": "未找到可分析资产。", "risk_items": [],
            "capacity_notes": [], "recommendations": ["先执行资产纳管扫描（/api/assets/scan/start）"],
            "scope": {"assets": 0},
        }
        return {
            "title": "云资产健康巡检报告",
            "content_md": _render_asset_markdown(structured, 0, {}, "") + "\n\n*本地模板生成：暂无资产数据*",
            "structured": structured,
            "model": "", "provider": "", "fallback": True, "duration_ms": int((time.time() - t0) * 1000),
            "reason": "no assets",
        }

    risk_items, capacity_notes, score = _asset_risk_items(db, assets)
    alert_summary = asset_service.alert_summary(db)
    structured = {
        "health_score": score,
        "summary": f"共 {len(assets)} 个资产，critical 风险 {sum(1 for r in risk_items if r['severity'] == 'critical')} 项，warning {sum(1 for r in risk_items if r['severity'] == 'warning')} 项；当前活跃资产告警 critical={alert_summary.get('critical', 0)} / warning={alert_summary.get('warning', 0)}。",
        "risk_items": risk_items,
        "capacity_notes": capacity_notes,
        "recommendations": [
            "对 CPU/内存持续超阈值实例评估扩容或限流，并结合最近变更加以核对",
            "非 Running 资产确认是否可下线，避免僵尸资源计入容量",
            "数据层实例确认自动备份与慢查询监控开启",
            "保持定期资产扫描，确保 CMDB 与实际一致",
        ],
        "scope": {"assets": len(assets), "window_days": 7},
    }
    fallback_reason = "LLM disabled"
    obj, reason = _llm_json(
        ASSET_REPORT_SYSTEM,
        (prompt or "生成云资产健康巡检报告")
        + "\n\n资产与指标：" + json.dumps({
            "assets": [{
                "id": a.id, "service": a.service, "region": a.region, "status": a.status,
                "group": a.group_name, "metrics": asset_service._latest_metrics(db, a.id),
            } for a in assets],
            "alert_summary": alert_summary,
        }, ensure_ascii=False)[:12000],
        {"health_score", "summary", "risk_items", "recommendations"},
    )
    fallback = True
    if obj:
        structured["health_score"] = int(obj.get("health_score", score)
                                        if str(obj.get("health_score", "")).lstrip("-").isdigit() else score)
        structured["summary"] = str(obj.get("summary") or structured["summary"])
        if isinstance(obj.get("risk_items"), list) and obj["risk_items"]:
            structured["risk_items"] = obj["risk_items"]
        if isinstance(obj.get("recommendations"), list) and obj["recommendations"]:
            structured["recommendations"] = [str(x) for x in obj["recommendations"]]
        fallback = False
        fallback_reason = ""
    else:
        fallback_reason = reason

    content_md = (obj or {}).get("content_md") if obj else None
    if not content_md:
        note = "" if not fallback else f"LLM 不可用，使用本地模板生成：{fallback_reason}"
        content_md = _render_asset_markdown(structured, len(assets), alert_summary, note)

    return {
        "title": "云资产健康巡检报告",
        "content_md": content_md,
        "structured": structured,
        "model": settings.llm_model if not fallback else "",
        "provider": settings.llm_provider if not fallback else "",
        "fallback": fallback,
        "duration_ms": int((time.time() - t0) * 1000),
        "reason": fallback_reason,
    }


# ---------------- 模块二：故障报告（Incident 复盘） ----------------

def _dt(v) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", ""))
    except Exception:
        return None


def _incident_metrics(d) -> dict:
    started = _dt(d.get("started_at"))
    resolved = _dt(d.get("resolved_at"))
    evidences = d.get("evidences") or []
    created = [c for c in (_dt(e.get("created_at")) for e in evidences) if c]
    mttd = int((min(created) - started).total_seconds()) if started and created else None
    ack_ts = None
    for e in evidences:
        if e.get("type") == "action" and "acknowledged" in (e.get("content") or "").lower():
            ack_ts = _dt(e.get("created_at"))
            break
    mtta = int((ack_ts - started).total_seconds()) if started and ack_ts else None
    mttr = int((resolved - started).total_seconds()) if started and resolved else None
    return {
        "mttd_sec": max(0, mttd) if mttd is not None else None,
        "mtta_sec": max(0, mtta) if mtta is not None else None,
        "mttr_sec": max(0, mttr) if mttr is not None else None,
    }


def _build_timeline(d: dict) -> list[dict]:
    events: list[tuple[str, dict]] = []
    for a in d.get("alerts") or []:
        ts = (a.get("starts_at") or "")[:19].replace("T", " ")
        events.append((ts, {"ts": ts, "kind": "alert",
                            "event": f"告警 {a.get('alertname')} [{a.get('severity')}] {a.get('summary') or a.get('description') or ''}".strip()}))
    for e in d.get("evidences") or []:
        ts = str(e.get("created_at") or "")[:19].replace("T", " ")
        events.append((ts, {"ts": ts, "kind": e.get("type") or "evidence",
                            "event": (e.get("content") or "")[:300]}))
    if d.get("resolved_at"):
        ts = str(d["resolved_at"])[:19].replace("T", " ")
        events.append((ts, {"ts": ts, "kind": "resolved", "event": "Incident 已解决"}))
    events.sort(key=lambda x: x[0])
    return [e for _, e in events]


def _similar_incidents(db: Session, inc: Incident, limit: int = 5) -> list[dict]:
    q = db.query(Incident).filter(Incident.id != inc.id)
    cond = (Incident.service == inc.service) | (Incident.root_cause == inc.root_cause)
    rows = q.filter(cond).order_by(Incident.last_seen_at.desc()).limit(limit).all()
    return [{
        "id": r.id, "title": r.title, "service": r.service, "root_cause": r.root_cause,
        "status": r.status, "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None,
    } for r in rows]


def _default_action_items(d: dict) -> list[dict]:
    items = []
    if (d.get("change_correlation") or {}).get("suspected"):
        items.append({"title": "复盘并回滚/修正最近变更，补充发布前检查项", "priority": "high", "type": "prevention"})
    rc = (d.get("root_cause") or "")
    if rc in ("", "待确认"):
        items.append({"title": "补充该场景的 RCA 规则或证据采集项，避免根因待确认", "priority": "medium", "type": "detection"})
    if not any(e.get("type") == "runbook" for e in (d.get("evidences") or [])):
        items.append({"title": "为该告警补充 Runbook（当前未匹配到）", "priority": "medium", "type": "response"})
    items.append({"title": "为该类告警补充静默/抑制规则，降低重复噪声", "priority": "low", "type": "detection"})
    items.append({"title": "在复盘会确认行动项负责人与截止时间", "priority": "low", "type": "response"})
    return items


def _as_text(v) -> str:
    """LLM 字段类型不稳定（str / dict / list），渲染前统一转可读文本。"""
    if v is None or v == "":
        return "-"
    if isinstance(v, str):
        return v
    if isinstance(v, (dict, list)):
        try:
            return json.dumps(v, ensure_ascii=False, indent=1)
        except Exception:
            return str(v)
    return str(v)


def _render_incident_markdown(structured: dict, d: dict, fallback_note: str = "") -> str:
    m = structured.get("metrics") or {}
    def sec(secs):
        if secs is None:
            return "-"
        if secs < 60:
            return f"{secs}s"
        if secs < 3600:
            return f"{secs // 60}m{secs % 60}s"
        return f"{secs // 3600}h{(secs % 3600) // 60}m"

    lines = [
        f"# 故障复盘报告 #{d.get('id')}：{structured.get('title') or d.get('title')}",
        "",
        "## 基本信息",
        f"- 状态：{d.get('status')}　严重级别：{d.get('severity')}　默认置信度：{d.get('confidence')}%",
        f"- 服务：{d.get('service')}　集群：{d.get('cluster')}　命名空间：{d.get('namespace')}",
        f"- 开始时间：{str(d.get('started_at') or '')[:19].replace('T', ' ')}　恢复时间：{str(d.get('resolved_at') or '-')[:19].replace('T', ' ')}",
        f"- 关联告警数：{d.get('alert_count')}",
        "",
        "## 影响面",
        _as_text(structured.get("impact")),
        "",
        "## 关键时间指标",
        f"- MTTD（告警→首条证据）：{sec(m.get('mttd_sec'))}",
        f"- MTTA（告警→确认）：{sec(m.get('mtta_sec'))}",
        f"- MTTR（告警→解决）：{sec(m.get('mttr_sec'))}",
        "",
        "## 根因判断",
        "",
        f"**{_as_text(structured.get('root_cause_ai') or d.get('root_cause') or '待确认')}**（置信度 {d.get('confidence')}%）",
        "",
        (structured.get("change_correlation") or {}).get("text", "-")
        if isinstance(structured.get("change_correlation"), dict) else (structured.get("change_correlation") or "-"),
        "",
        "## 时间线",
    ]
    for t in structured.get("timeline") or []:
        lines.append(f"- {t.get('ts')} [{t.get('kind')}] {t.get('event')}")
    lines += ["", "## 处置回顾", _as_text(structured.get("response_review")), "", "## 行动项"]
    for i, a in enumerate(structured.get("action_items") or [], 1):
        if isinstance(a, dict):
            lines.append(f"{i}. [{a.get('priority', 'medium')}/{a.get('type', 'response')}] {_as_text(a.get('title') or a)}")
        else:
            lines.append(f"{i}. {_as_text(a)}")
    sims = structured.get("similar_incidents") or []
    if sims:
        lines += ["", "## 相似历史事件"]
        for s in sims:
            lines.append(f"- #{s.get('id')} {s.get('title')}（{s.get('root_cause')}，{s.get('status')}）")
    if fallback_note:
        lines += ["", f"*{fallback_note}*"]
    return "\n".join(lines)


def generate_incident_fault(db: Session, incident: Incident, prompt: str | None = None) -> dict:
    t0 = time.time()
    d = incident_to_dict(incident)
    changes = find_recent_changes(db, incident.service, incident.cluster)
    metrics = _incident_metrics(d)
    timeline = _build_timeline(d)
    similar = _similar_incidents(db, incident)
    d["change_correlation"] = {
        "suspected": bool(changes),
        "window_minutes": settings.change_correlation_minutes,
        "changes": [{
            "id": c.id, "source": c.source, "version": c.version, "operator": c.operator,
            "summary": c.summary, "occurred_at": c.occurred_at.isoformat(),
        } for c in changes],
    }
    d.setdefault("resolved_at", None)

    change_text = ("故障前存在相关变更，疑似变更引入：" + "；".join(
        f"变更#{c.id} {c.summary or c.version}" for c in changes)) if changes else "故障前时间窗内无匹配变更"

    structured = {
        "title": d.get("title"),
        "severity": d.get("severity"),
        "impact": f"服务 {d.get('service')}，集群 {d.get('cluster')}，命名空间 {d.get('namespace')}，涉及 {d.get('alert_count')} 条告警，严重级别 {d.get('severity')}。",
        "root_cause_ai": d.get("root_cause") or "待确认",
        "confidence": d.get("confidence"),
        "change_correlation": {
            "suspected": bool(changes),
            "window_minutes": settings.change_correlation_minutes,
            "changes": d["change_correlation"]["changes"],
            "text": change_text,
        },
        "response_review": _review_text(metrics, d),
        "timeline": timeline,
        "action_items": _default_action_items(d),
        "similar_incidents": similar,
        "metrics": metrics,
    }

    obj, reason = _llm_json(
        INCIDENT_REPORT_SYSTEM,
        (prompt or "生成故障复盘报告")
        + "\n\n事件上下文：" + json.dumps({
            "incident": {k: d.get(k) for k in (
                "id", "title", "severity", "status", "service", "cluster", "namespace",
                "alert_count", "started_at", "last_seen_at", "resolved_at", "root_cause",
                "confidence", "summary", "suggestion")},
            "alerts": d.get("alerts", [])[:15],
            "evidences": d.get("evidences", [])[:20],
            "recent_changes": d["change_correlation"],
            "metrics": metrics,
            "similar_incidents": similar,
        }, ensure_ascii=False, default=str)[:12000],
        {"root_cause_ai"},
    )

    fallback = True
    if obj:
        for k in ("title", "impact", "root_cause_ai", "response_review"):
            if obj.get(k):
                structured[k] = obj[k]
        if obj.get("change_correlation"):
            if isinstance(structured.get("change_correlation"), dict):
                structured["change_correlation"]["text"] = str(obj["change_correlation"])
            else:
                structured["change_correlation"] = str(obj["change_correlation"])
        if isinstance(obj.get("action_items"), str) and obj["action_items"].strip():
            obj["action_items"] = [{"title": ln.strip("-• ").strip(), "priority": "medium", "type": "response"}
                                   for ln in obj["action_items"].splitlines() if ln.strip()][:8]
        if isinstance(obj.get("action_items"), list) and obj["action_items"]:
            structured["action_items"] = [
                {"title": str(x.get("title", x)) if isinstance(x, dict) else str(x),
                 "priority": (x.get("priority", "medium") if isinstance(x, dict) else "medium"),
                 "type": (x.get("type", "response") if isinstance(x, dict) else "response")}
                for x in obj["action_items"]
            ]
        fallback = False

    note = "" if not fallback else f"LLM 不可用，使用本地模板生成：{reason}"
    rendered = _render_incident_markdown(structured, d, note)
    content_md = (obj or {}).get("content_md") if obj else None
    # 小模型常交回极短的 content_md：短于阈值时补充结构化渲染章节，保证复盘信息密度
    if not content_md:
        content_md = rendered
    elif len(str(content_md)) < max(300, int(len(rendered) * 0.6)):
        content_md = str(content_md).rstrip() + "\n\n---\n\n" + rendered

    return {
        "title": f"故障复盘报告：{structured.get('title')}",
        "content_md": content_md,
        "structured": structured,
        "model": settings.llm_model if not fallback else "",
        "provider": settings.llm_provider if not fallback else "",
        "fallback": fallback,
        "duration_ms": int((time.time() - t0) * 1000),
        "reason": "" if not fallback else reason,
    }


def _review_text(metrics: dict, d: dict) -> str:
    parts = []
    if metrics.get("mtta_sec") is None:
        parts.append("告警后尚未确认（MTTA 空），建议尽快认领")
    else:
        parts.append(f"首次确认耗时 {metrics['mtta_sec']}s")
    if metrics.get("mttr_sec") is None:
        parts.append("事件尚未解决")
    else:
        parts.append(f"恢复耗时 {metrics['mttr_sec']}s")
    if (d.get("root_cause") or "") == "待确认":
        parts.append("根因尚未确认，建议补充证据后重算或人工定性")
    return "；".join(parts) + "。"


# ---------------- 统一入口 ----------------

def run_report(db: Session, kind: str, target_id: str | None = None,
               params: dict | None = None, created_by: str = settings.operator_name) -> AIReport:
    params = params or {}
    if kind == "asset_health":
        result = generate_asset_health(db, asset_ids=params.get("asset_ids"), prompt=params.get("prompt"))
        target_type = "none"
        target_id = "" if not params.get("asset_ids") else ",".join(params["asset_ids"])[:120]
    elif kind == "incident_fault":
        if not target_id:
            raise ValueError("target_id (incident id) is required for incident_fault")
        try:
            iid = int(str(target_id).split(",")[0].lstrip("#"))
        except ValueError:
            raise ValueError("target_id must be an incident id")
        incident = db.get(Incident, iid)
        if not incident:
            raise ValueError("Incident not found")
        result = generate_incident_fault(db, incident, prompt=params.get("prompt"))
        target_type = "incident"
        target_id = str(incident.id)
    elif kind in ("noise_audit", "slo_review", "capacity_outlook"):
        from app.services import report_templates
        result = report_templates.generate_template(db, kind, params)
        target_type = "none"
        target_id = ""
    else:
        raise ValueError("unknown report type")

    rep = AIReport(
        type=kind, target_type=target_type, target_id=str(target_id or ""),
        title=result["title"], content_md=result["content_md"], structured=result.get("structured") or {},
        model=result.get("model", ""), provider=result.get("provider", ""),
        fallback=bool(result.get("fallback")), duration_ms=int(result.get("duration_ms", 0)),
        created_by=created_by,
    )
    db.add(rep)
    db.commit()
    db.refresh(rep)
    return rep
