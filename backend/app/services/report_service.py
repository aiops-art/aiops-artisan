"""周期运行报告（周报/月报）：聚合 SLA/SLO、事件、运维指令、巡检、审计 → Markdown / PDF。"""
import io
import re
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models.models import AuditLog, Incident, InspectionRun, OpsRun
from app.services import slo_service


def _pct(v):
    return "-" if v is None else f"{v:.1f}%"


def _min(v):
    return "-" if v is None else f"{v:.1f} 分钟"


def build_periodic(db: Session, days: int = 7, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    days = max(1, min(int(days), 365))
    since = now - timedelta(days=days)
    title = f"AIOps Artisan Copilot 周期运行报告（近 {days} 天）"
    ov = slo_service.compute_overview(db, days, now)
    o = ov["overall"]

    ops_rows = [r for r in db.query(OpsRun).all() if r.created_at and r.created_at >= since]
    ops_total = len(ops_rows)
    ops_ok = sum(1 for r in ops_rows if r.status == "succeeded")
    ops_fail = sum(1 for r in ops_rows if r.status == "failed")
    ops_pending = sum(1 for r in ops_rows if r.status == "pending_approval")
    ops_sim = sum(1 for r in ops_rows if r.simulated)
    ops_by_type: dict[str, int] = {}
    for r in ops_rows:
        ops_by_type[r.type] = ops_by_type.get(r.type, 0) + 1

    insp_rows = [r for r in db.query(InspectionRun).all() if r.created_at and r.created_at >= since]
    insp_anomaly = sum(1 for r in insp_rows if r.status == "anomaly")

    audit_count = sum(1 for a in db.query(AuditLog).all() if a.created_at and a.created_at >= since)
    open_high = [i for i in db.query(Incident).all() if i.status != "resolved" and i.severity == "critical"]

    lines: list[str] = []
    lines.append(f"# {title}")
    lines.append("")
    lines.append(f"- 报告周期：{since.strftime('%Y-%m-%d')} ~ {now.strftime('%Y-%m-%d')}（UTC）")
    lines.append(f"- 生成时间：{now.strftime('%Y-%m-%d %H:%M:%S')} UTC")
    lines.append("")
    lines.append("## 1. 总览")
    lines.append("")
    lines.append("| 指标 | 数值 |")
    lines.append("| --- | --- |")
    lines.append(f"| 事件总数 / 已解决 | {o['incidents']} / {o['resolved']} |")
    lines.append(f"| 严重（critical）事件 | {o['critical']} |")
    lines.append(f"| 平均 MTTA | {_min(o['mtta_avg_min'])}（目标 ≤{o['mtta_target_min']} 分钟） |")
    lines.append(f"| 平均 MTTR | {_min(o['mttr_avg_min'])}（目标 ≤{o['mttr_target_min']} 分钟） |")
    lines.append(f"| 可用性 | {_pct(o['availability_pct'])}（目标 ≥{o['availability_target_pct']}%） |")
    lines.append(f"| SLA 达成率 | {_pct(o['sla_compliance_pct'])} |")
    lines.append(f"| 错误预算剩余 | {_pct(o['budget_remaining_pct'])}（燃烧率 {o['burn_rate']}） |")
    lines.append("")
    lines.append("## 2. SLO 明细")
    lines.append("")
    lines.append("| SLO | 服务 | 可用性 | 目标 | MTTR | SLA 达成率 | 错误预算剩余 | 燃烧率 | 状态 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    if ov["slos"]:
        for s in ov["slos"]:
            lines.append(f"| {s['name']} | {s['service']} | {_pct(s['availability_pct'])} | {s['availability_target_pct']}% | "
                         f"{_min(s['mttr_avg_min'])} | {_pct(s['sla_compliance_pct'])} | {_pct(s['budget_remaining_pct'])} | "
                         f"{s['burn_rate']} | {s['status']} |")
    else:
        lines.append("| （未配置 SLO） | - | - | - | - | - | - | - | - |")
    lines.append("")
    lines.append("## 3. 服务维度 SLA")
    lines.append("")
    lines.append("| 服务 | 事件 | 已解决 | MTTA | MTTR | 可用性 | SLA 达成率 | 燃烧率 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for s in ov["services"][:15]:
        lines.append(f"| {s['service']} | {s['incidents']} | {s['resolved']} | {_min(s['mtta_avg_min'])} | {_min(s['mttr_avg_min'])} | "
                     f"{_pct(s['availability_pct'])} | {_pct(s['sla_compliance_pct'])} | {s['burn_rate']} |")
    lines.append("")
    lines.append("## 4. 运维指令")
    lines.append("")
    lines.append(f"- 指令总数：{ops_total}（成功 {ops_ok} / 失败 {ops_fail} / 待审批 {ops_pending}；模拟器 {ops_sim}）")
    if ops_by_type:
        lines.append("- 类型分布：" + "、".join(f"{k} {v}" for k, v in sorted(ops_by_type.items())))
    lines.append("")
    lines.append("## 5. 巡检任务")
    lines.append("")
    lines.append(f"- 巡检执行：{len(insp_rows)} 次，其中异常 {insp_anomaly} 次")
    lines.append("")
    lines.append("## 6. 风险与建议")
    lines.append("")
    risks = []
    if open_high:
        risks.append(f"仍有 {len(open_high)} 个未解决的 critical 事件：" + "、".join(f"#{i.id} {i.title}" for i in open_high[:5]))
    for s in ov["slos"]:
        if s["status"] == "breached":
            risks.append(f"SLO「{s['name']}」已违约：可用性 {_pct(s['availability_pct'])} / 目标 {s['availability_target_pct']}%，燃烧率 {s['burn_rate']}")
        elif s["status"] == "at_risk":
            risks.append(f"SLO「{s['name']}」错误预算消耗较快：剩余 {_pct(s['budget_remaining_pct'])}")
    if o["mtta_avg_min"] is not None and o["mtta_avg_min"] > o["mtta_target_min"]:
        risks.append(f"平均 MTTA {_min(o['mtta_avg_min'])} 超过目标 {o['mtta_target_min']} 分钟")
    if insp_anomaly:
        risks.append(f"巡检发现 {insp_anomaly} 次异常，请查看巡检记录")
    lines.extend([f"- {r}" for r in risks] if risks else ["- 本周期无突出风险"])
    lines.append("")
    lines.append(f"## 7. 审计")
    lines.append("")
    lines.append(f"- 本周期审计记录 {audit_count} 条")
    lines.append("")
    md = "\n".join(lines)
    stats = {
        "days": days, "generated_at": now.isoformat(), "incidents": o["incidents"], "resolved": o["resolved"],
        "mtta_avg_min": o["mtta_avg_min"], "mttr_avg_min": o["mttr_avg_min"],
        "availability_pct": o["availability_pct"], "sla_compliance_pct": o["sla_compliance_pct"],
        "budget_remaining_pct": o["budget_remaining_pct"], "ops_total": ops_total, "ops_ok": ops_ok,
        "inspections": len(insp_rows), "inspection_anomalies": insp_anomaly, "audit_records": audit_count,
    }
    return {"title": title, "days": days, "markdown": md, "stats": stats}


def render_pdf(markdown_text: str) -> bytes:
    """把周期报告 Markdown 渲染为 PDF（reportlab + STSong-Light 中文字体；无 reportlab 抛 RuntimeError）。"""
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    except Exception as e:
        raise RuntimeError(f"reportlab 未安装：{e}")
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    h1 = ParagraphStyle("h1", fontName="STSong-Light", fontSize=16, leading=22, spaceAfter=8)
    h2 = ParagraphStyle("h2", fontName="STSong-Light", fontSize=12.5, leading=18, spaceBefore=8, spaceAfter=4)
    body = ParagraphStyle("body", fontName="STSong-Light", fontSize=9.5, leading=14, spaceAfter=2)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=16 * mm, bottomMargin=16 * mm)
    flow = []
    for raw in markdown_text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            flow.append(Spacer(1, 3))
            continue
        esc = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if esc.startswith("### "):
            flow.append(Paragraph(esc[4:], h2)); continue
        if esc.startswith("## "):
            flow.append(Paragraph(esc[3:], h2)); continue
        if esc.startswith("# "):
            flow.append(Paragraph(esc[2:], h1)); continue
        if esc.startswith("|"):
            cells = [c.strip() for c in esc.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells if c):
                continue
            flow.append(Paragraph(" ｜ ".join(cells), body)); continue
        if esc.startswith("- "):
            flow.append(Paragraph("• " + esc[2:], body)); continue
        flow.append(Paragraph(esc, body))
    doc.build(flow)
    return buf.getvalue()
