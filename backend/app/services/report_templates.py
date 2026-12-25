"""确定性模板报告（无需 LLM）：告警降噪审计 / SLO 复盘 / 资产容量趋势。"""
import time
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.asset_constants import METRIC_THRESHOLDS
from app.models.models import Alert, Asset, CmsMetric, Incident
from app.services import noise_reducer, slo_service, tuning_service
from app.services.governance_service import noise_analytics


def _stamp() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC")


def _wrap(title: str, summary: str, sections: list[tuple[str, list[str]]], structured: dict) -> dict:
    lines = [f"# {title}", "", f"> 生成时间：{_stamp()} ｜ 数据来源：平台现有数据 ｜ 降级模板（零 token）", "",
             "## 摘要", "", summary, ""]
    for heading, bullets in sections:
        lines += [f"## {heading}", ""]
        lines += [f"- {b}" for b in bullets] if bullets else ["- 暂无数据"]
        lines.append("")
    return {
        "title": title,
        "content_md": "\n".join(lines).rstrip() + "\n",
        "structured": structured,
        "model": "template",
        "provider": "template",
        "fallback": True,
        "duration_ms": 0,
    }


def generate_noise_audit(db: Session, days: int = 7) -> dict:
    days = max(1, min(int(days), 90))
    na = noise_analytics(db, days=days)
    clusters = noise_reducer.cluster_alerts(db, days=days)
    fbw = noise_reducer.feedback_weights(db, days=days)
    tuning = tuning_service.suggestions(db, days=days)
    total = na["alerts_total"]
    muted = na["silenced_alerts"] + na["suppressed_alerts"]
    rate = round(muted * 100 / max(1, total), 1)
    title = f"告警降噪审计报告（近 {days} 天）"
    summary = (f"共扫描 {total} 条告警，静默/抑制 {muted} 条（{rate}%）；"
               f"相似聚类识别 {clusters['cluster_count']} 组、可合并 {clusters['mergeable_alerts']} 条"
               f"（潜在再降噪 {clusters['potential_reduction_pct']}%）。")
    top_names = ", ".join("{0}×{1}".format(x["alertname"], x["total"]) for x in na["top_alertnames"][:5]) or "无"
    sections = [
        ("告警质量", [
            f"Top 告警：{top_names}",
            f"误报反馈：{fbw['false_positive']} 误报 / {fbw['true_positive']} 有效（误报率 {fbw['false_positive_rate']}%）",
            f"活跃静默规则：{na['active_silences']} 条",
        ]),
        ("相似聚合建议", [
            f"簇 #{i+1}：{c['size']} 条，相似度 {c['avg_similarity']}，告警 {', '.join(c['alertnames'])}，服务 {', '.join(c['services'])}"
            for i, c in enumerate(clusters["clusters"][:8])
        ]),
        ("调优建议", [f"{s['title']}：{s['message']}" for s in tuning["suggestions"][:8]]),
        ("行动项", [
            "对高频误报告警配置静默或调整阈值，并观察后续误报率变化",
            "对同服务同时间窗的连带告警启用抑制规则，减少重复事件",
            "持续用事件反馈（true_positive / false_positive）回流校准规则",
        ]),
    ]
    return _wrap(title, summary, sections, {
        "days": days, "alerts_total": total, "muted": muted, "muted_pct": rate,
        "clusters": clusters["cluster_count"], "mergeable": clusters["mergeable_alerts"],
        "feedback_weights": fbw, "suggestions": len(tuning["suggestions"]),
    })


def generate_slo_review(db: Session, days: int = 30) -> dict:
    days = max(1, min(int(days), 90))
    ov = slo_service.compute_overview(db, days=days)
    overall = ov.get("overall", {})
    total_inc = db.query(func.count(Incident.id)).scalar() or 0
    open_inc = db.query(func.count(Incident.id)).filter(Incident.status != "resolved").scalar() or 0
    title = f"SLO 与事件响应复盘（近 {days} 天）"
    summary = (f"累计事件 {total_inc} 起，未解决 {open_inc} 起；"
               f"可用性 {overall.get('availability_pct', '-')}%，MTTA {overall.get('mtta_min', '-')} 分钟，"
               f"MTTR {overall.get('mttr_min', '-')} 分钟。")
    sections = [
        ("SLO 指标", [f"{k}: {v}" for k, v in overall.items() if not isinstance(v, (list, dict))][:12]),
        ("事件分布", [
            f"状态 open/未解决：{open_inc} / {total_inc}",
            "建议对未解决事件核对责任人与升级策略，避免超期",
        ]),
        ("行动项", [
            "为关键服务设定明确的 SLO 目标与错误预算",
            "对高频根因建立 Runbook 与自愈建议，缩短 MTTR",
        ]),
    ]
    return _wrap(title, summary, sections, {"days": days, "overview": ov, "incidents_total": total_inc, "open": open_inc})


def generate_capacity_outlook(db: Session, days: int = 7) -> dict:
    days = max(1, min(int(days), 90))
    assets = db.query(Asset).all()
    metrics = db.query(CmsMetric).all()
    high: list[str] = []
    for m in metrics:
        key = (m.metric_name or "").lower()
        th = METRIC_THRESHOLDS.get(key)
        if th and m.value >= th[0]:
            high.append(f"{m.asset_id} {m.metric_name}={m.value:g}（阈值 {th[0]}）")
    title = f"资产容量趋势报告（近 {days} 天）"
    summary = f"纳管资产 {len(assets)} 个，指标点 {len(metrics)} 条，超阈值项 {len(high)} 个。"
    sections = [
        ("容量风险", high[:15]),
        ("资产分组", [f"{g}: {n} 个" for g, n in
                   sorted((g, sum(1 for a in assets if a.group_name == g)) for g in {a.group_name for a in assets})]),
        ("行动项", [
            "对持续高水位资产评估扩容或限流，结合近期变更关联判断",
            "清理过期指标与日志，避免磁盘/存储类告警反复触发",
        ]),
    ]
    return _wrap(title, summary, sections, {
        "days": days, "assets": len(assets), "metrics": len(metrics),
        "over_threshold": len(high), "risk_items": high[:20],
    })


TEMPLATE_KINDS = {"noise_audit": generate_noise_audit, "slo_review": generate_slo_review, "capacity_outlook": generate_capacity_outlook}


def generate_template(db: Session, kind: str, params: dict | None = None) -> dict:
    t0 = time.time()
    params = params or {}
    res = TEMPLATE_KINDS[kind](db, days=int(params.get("days") or (30 if kind == "slo_review" else 7)))
    res["duration_ms"] = int((time.time() - t0) * 1000)
    return res
