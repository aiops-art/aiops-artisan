"""复盘自动沉淀（Runbook 草稿） + 相似历史事件关联。"""
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.models import Alert, Evidence, Incident, Runbook


def find_similar(db: Session, incident: Incident, limit: int = 3) -> list[dict]:
    """找同服务/同根因的历史已解决事件（打分：同服务 +3、同根因 +2、同集群 +1，>=2 入选）。"""
    rows = (db.query(Incident)
            .filter(Incident.status == "resolved", Incident.id != incident.id)
            .order_by(Incident.last_seen_at.desc()).limit(300).all())
    scored = []
    for r in rows:
        score = 0
        if r.service and incident.service and r.service == incident.service:
            score += 3
        if r.root_cause and incident.root_cause and r.root_cause == incident.root_cause:
            score += 2
        if r.cluster and incident.cluster and r.cluster == incident.cluster:
            score += 1
        if score >= 2:
            scored.append((score, r))
    scored.sort(key=lambda x: (x[0], x[1].last_seen_at or datetime.min), reverse=True)
    out = []
    for sc, r in scored[:limit]:
        dur = None
        if r.resolved_at and r.started_at:
            dur = max(0, int((r.resolved_at - r.started_at).total_seconds()))
        out.append({
            "id": r.id, "title": r.title, "service": r.service, "cluster": r.cluster,
            "root_cause": r.root_cause, "confidence": r.confidence, "score": sc,
            "resolved_at": r.resolved_at.isoformat() if r.resolved_at else None, "duration_sec": dur,
        })
    return out


def _build_steps(incident: Incident, similar: list[dict]) -> str:
    lines = [
        "> 本 Runbook 由事件复盘自动生成草稿，请人工复核并补充。",
        "",
        "## 症状",
        f"- 标题：{incident.title}",
        f"- 服务：{incident.service} / 集群：{incident.cluster} / 命名空间：{incident.namespace}",
        f"- 根因判断：{incident.root_cause or '待确认'}（置信度 {incident.confidence or 0}%）",
        f"- 摘要：{incident.summary or '-'}",
        "",
        "## 处置步骤（来自本次处置建议，逐条确认后执行）",
    ]
    sug = (incident.suggestion or "").split("[Runbook]")[0].strip()
    if sug:
        for ln in sug.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            lines.append(ln if (ln[0].isdigit() or ln.startswith("-")) else f"1. {ln}")
    else:
        lines += ["1. 参考事件摘要确认问题范围", "2. 验证修复后标记事件解决"]
    if similar:
        lines += ["", "## 关联历史事件"]
        for s in similar:
            lines.append(f"- #{s['id']} {s['title']}（根因 {s['root_cause'] or '-'}）")
    return "\n".join(lines)


def on_incident_resolved(db: Session, incident: Incident) -> dict:
    """事件解决后自动沉淀：写相似事件证据 + 生成 Runbook 草稿（幂等）。"""
    exists = (db.query(Evidence)
              .filter(Evidence.incident_id == incident.id, Evidence.source == "postmortem").first())
    if exists:
        return {"skipped": True}
    similar = find_similar(db, incident)
    if similar:
        parts = []
        for s in similar:
            dur = f"用时 {s['duration_sec']}s" if s["duration_sec"] is not None else "已解决"
            parts.append(f"#{s['id']} {s['title']}（根因 {s['root_cause'] or '-'}，{dur}）")
        db.add(Evidence(incident_id=incident.id, type="postmortem", source="postmortem",
                        content="相似历史事件：" + "；".join(parts)))

    root = (incident.root_cause or "").strip() or "待确认"
    name = f"[自动复盘] {incident.service} · {root}"[:200]
    rb = db.query(Runbook).filter(Runbook.name == name).first()
    draft_id = None
    if not rb:
        alerts = db.query(Alert).filter(Alert.incident_id == incident.id).all()
        tokens = {root} | {a.alertname for a in alerts if a.alertname}
        symptom = ",".join(sorted({str(t).strip().lower() for t in tokens if t and str(t).strip()}))[:255]
        rb = Runbook(name=name, service=incident.service or "*", symptom=symptom,
                     steps_md=_build_steps(incident, similar))
        db.add(rb)
        db.flush()
        draft_id = rb.id
        db.add(Evidence(incident_id=incident.id, type="action", source="postmortem",
                        content=f"已自动沉淀 Runbook 草稿 #{rb.id}：{name}"))
    db.commit()
    return {"skipped": False, "similar": similar, "runbook_id": draft_id, "runbook_name": name}
