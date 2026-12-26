"""运维闭环扩展模块路由：值班升级 / 变更窗口冻结 / SLO-SLA / 定时巡检 / 知识检索 / IM 快捷操作 / 周期报告。"""
import html
import json
import threading
import time
import urllib.parse
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.security import audit, require_role
from app.models.models import (ChangeWindow, EscalationPolicy, Incident, InspectionPlan, InspectionRun,
                               OnCallShift, Slo)
from app.services import (change_window_service, im_service, inspection_service, knowledge_service,
                          oncall_service, report_service, slo_service)

router = APIRouter()
W = [Depends(require_role("operator"))]


def _dt(v: str | None, field: str) -> datetime:
    if not v:
        raise HTTPException(status_code=400, detail=f"{field} 必填（ISO 时间，如 2026-12-24T09:00:00）")
    try:
        return datetime.fromisoformat(str(v).replace("Z", ""))
    except Exception:
        raise HTTPException(status_code=400, detail=f"{field} 时间格式非法：{v}")


# ================= 值班排班 / 升级策略 =================
class ShiftIn(BaseModel):
    schedule_name: str = "default"
    user_name: str
    contact: str = ""
    start_at: str
    end_at: str


class PolicyIn(BaseModel):
    name: str = "default"
    enabled: bool = True
    steps: list[dict] = []


@router.get("/oncall/shifts")
def list_shifts(db: Session = Depends(get_db)):
    rows = db.query(OnCallShift).order_by(OnCallShift.start_at.desc()).limit(100).all()
    return {"shifts": [oncall_service.shift_to_dict(s) for s in rows]}


@router.post("/oncall/shifts", dependencies=W)
def create_shift(body: ShiftIn, db: Session = Depends(get_db)):
    st, en = _dt(body.start_at, "start_at"), _dt(body.end_at, "end_at")
    if en <= st:
        raise HTTPException(status_code=400, detail="end_at 必须晚于 start_at")
    row = OnCallShift(schedule_name=body.schedule_name or "default", user_name=body.user_name.strip(),
                      contact=body.contact, start_at=st, end_at=en)
    if not row.user_name:
        raise HTTPException(status_code=400, detail="user_name 必填")
    db.add(row); db.commit(); db.refresh(row)
    audit("oncall.shift_create", str(row.id), detail=f"{row.user_name} {st.isoformat()}~{en.isoformat()}")
    return oncall_service.shift_to_dict(row)


@router.delete("/oncall/shifts/{shift_id}", dependencies=W)
def delete_shift(shift_id: int, db: Session = Depends(get_db)):
    row = db.get(OnCallShift, shift_id)
    if not row:
        raise HTTPException(status_code=404, detail="shift not found")
    db.delete(row); db.commit()
    audit("oncall.shift_delete", str(shift_id))
    return {"ok": True}


@router.get("/oncall/policies")
def list_policies(db: Session = Depends(get_db)):
    rows = db.query(EscalationPolicy).order_by(EscalationPolicy.id.desc()).all()
    return {"policies": [oncall_service.policy_to_dict(p) for p in rows]}


@router.post("/oncall/policies", dependencies=W)
def create_policy(body: PolicyIn, db: Session = Depends(get_db)):
    steps = []
    for st in body.steps or []:
        try:
            steps.append({"after_minutes": int(st.get("after_minutes") or 0), "notify": str(st.get("notify") or "").strip()})
        except Exception:
            raise HTTPException(status_code=400, detail="steps 格式：{after_minutes: int, notify: str}")
    steps.sort(key=lambda x: x["after_minutes"])
    row = EscalationPolicy(name=body.name or "default", enabled=bool(body.enabled), steps=steps)
    db.add(row); db.commit(); db.refresh(row)
    audit("oncall.policy_create", str(row.id), detail=json.dumps(steps, ensure_ascii=False)[:200])
    return oncall_service.policy_to_dict(row)


@router.delete("/oncall/policies/{pid}", dependencies=W)
def delete_policy(pid: int, db: Session = Depends(get_db)):
    row = db.get(EscalationPolicy, pid)
    if not row:
        raise HTTPException(status_code=404, detail="policy not found")
    db.delete(row); db.commit()
    audit("oncall.policy_delete", str(pid))
    return {"ok": True}


@router.get("/oncall/now")
def oncall_now(db: Session = Depends(get_db)):
    sh = oncall_service.current_shift(db)
    pol = oncall_service.active_policy(db)
    return {"current": oncall_service.shift_to_dict(sh) if sh else None,
            "policy": oncall_service.policy_to_dict(pol) if pol else None}


@router.post("/oncall/escalate/run", dependencies=W)
def run_escalation(db: Session = Depends(get_db)):
    return oncall_service.run_escalation(db)


# ================= 变更窗口 / 发布冻结 =================
class WindowIn(BaseModel):
    name: str
    kind: str = "freeze"          # freeze | window
    scope: str = "all"
    start_at: str
    end_at: str
    reason: str = ""


@router.get("/change-windows")
def list_windows(db: Session = Depends(get_db)):
    rows = db.query(ChangeWindow).order_by(ChangeWindow.start_at.desc()).limit(100).all()
    now = datetime.utcnow()
    return {"windows": [change_window_service.to_dict(w) for w in rows],
            "enforce_window": bool(__import__("app.core.config", fromlist=["settings"]).settings.change_window_enforce),
            "now": now.isoformat()}


@router.post("/change-windows", dependencies=W)
def create_window(body: WindowIn, db: Session = Depends(get_db)):
    if body.kind not in ("freeze", "window"):
        raise HTTPException(status_code=400, detail="kind 必须是 freeze 或 window")
    st, en = _dt(body.start_at, "start_at"), _dt(body.end_at, "end_at")
    if en <= st:
        raise HTTPException(status_code=400, detail="end_at 必须晚于 start_at")
    row = ChangeWindow(name=body.name.strip() or body.kind, kind=body.kind, scope=(body.scope or "all").strip(),
                       start_at=st, end_at=en, reason=body.reason, created_by="")
    db.add(row); db.commit(); db.refresh(row)
    audit("change_window.create", str(row.id), detail=f"kind={row.kind} scope={row.scope} {st.isoformat()}~{en.isoformat()}")
    return change_window_service.to_dict(row)


@router.delete("/change-windows/{wid}", dependencies=W)
def delete_window(wid: int, db: Session = Depends(get_db)):
    row = db.get(ChangeWindow, wid)
    if not row:
        raise HTTPException(status_code=404, detail="window not found")
    db.delete(row); db.commit()
    audit("change_window.delete", str(wid))
    return {"ok": True}


@router.get("/change-windows/status")
def window_status(target: str | None = None, db: Session = Depends(get_db)):
    ok, why = change_window_service.check_write_allowed(db, target)
    return {"allowed": ok, "reason": why, "target": target}


# ================= SLO / SLA =================
class SloIn(BaseModel):
    name: str
    service: str = "*"
    availability_target: float = 99.9
    mtta_target_min: int = 5
    mttr_target_min: int = 30
    window_days: int = 30
    enabled: bool = True


@router.get("/slos")
def list_slos(db: Session = Depends(get_db)):
    return {"slos": [slo_service.slo_to_dict(s) for s in db.query(Slo).order_by(Slo.id).all()]}


@router.post("/slos", dependencies=W)
def create_slo(body: SloIn, db: Session = Depends(get_db)):
    if not (90 <= body.availability_target <= 100):
        raise HTTPException(status_code=400, detail="availability_target 需在 90~100 之间")
    row = Slo(name=body.name.strip() or body.service, service=(body.service or "*").strip(),
              availability_target=body.availability_target, mtta_target_min=max(1, body.mtta_target_min),
              mttr_target_min=max(1, body.mttr_target_min), window_days=max(1, min(body.window_days, 365)), enabled=body.enabled)
    db.add(row); db.commit(); db.refresh(row)
    audit("slo.create", str(row.id), detail=f"{row.name} service={row.service} target={row.availability_target}")
    return slo_service.slo_to_dict(row)


@router.delete("/slos/{sid}", dependencies=W)
def delete_slo(sid: int, db: Session = Depends(get_db)):
    row = db.get(Slo, sid)
    if not row:
        raise HTTPException(status_code=404, detail="slo not found")
    db.delete(row); db.commit()
    audit("slo.delete", str(sid))
    return {"ok": True}


@router.get("/sla/overview")
def sla_overview(days: int = Query(30, ge=1, le=365), db: Session = Depends(get_db)):
    return slo_service.compute_overview(db, days)


@router.get("/sla/export")
def sla_export(days: int = Query(30, ge=1, le=365), db: Session = Depends(get_db)):
    csv_text = slo_service.export_csv(db, days)
    return Response(content=csv_text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="aiops-sla-{days}d.csv"'})


# ================= 定时巡检 =================
class InspectPlanIn(BaseModel):
    name: str
    template_id: str = "disk_usage"
    target: str
    params: dict | None = None
    interval_minutes: int = 60
    enabled: bool = True


@router.get("/inspections/plans")
def list_inspection_plans(db: Session = Depends(get_db)):
    rows = db.query(InspectionPlan).order_by(InspectionPlan.id.desc()).all()
    return {"plans": [inspection_service.plan_to_dict(p) for p in rows]}


@router.post("/inspections/plans", dependencies=W)
def create_inspection_plan(body: InspectPlanIn, db: Session = Depends(get_db)):
    from app.services import ops_service
    tpl = ops_service.get_template(body.template_id)
    if not tpl:
        raise HTTPException(status_code=400, detail=f"模板不存在：{body.template_id}")
    if not tpl.get("readonly"):
        raise HTTPException(status_code=400, detail="巡检任务只允许使用只读模板（readonly=true）")
    try:
        target = ops_service._validate_target(tpl, body.target)
        params = ops_service._validate_params(tpl, body.params or {})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    extra = dict(body.params or {})
    if "threshold" in extra:
        try:
            params["threshold"] = float(extra["threshold"])
        except Exception:
            raise HTTPException(status_code=400, detail="threshold 必须是数字")
    row = InspectionPlan(name=body.name.strip() or tpl.get("name") or tpl["id"], template_id=body.template_id,
                         target=target, params=params, interval_minutes=max(1, int(body.interval_minutes or 60)),
                         enabled=body.enabled)
    db.add(row); db.commit(); db.refresh(row)
    audit("inspection.plan_create", str(row.id), detail=f"template={row.template_id} target={row.target} every={row.interval_minutes}m")
    return inspection_service.plan_to_dict(row)


@router.delete("/inspections/plans/{pid}", dependencies=W)
def delete_inspection_plan(pid: int, db: Session = Depends(get_db)):
    row = db.get(InspectionPlan, pid)
    if not row:
        raise HTTPException(status_code=404, detail="inspection plan not found")
    db.delete(row); db.commit()
    audit("inspection.plan_delete", str(pid))
    return {"ok": True}


@router.post("/inspections/plans/{pid}/run", dependencies=W)
def run_inspection_plan(pid: int, db: Session = Depends(get_db)):
    plan = db.get(InspectionPlan, pid)
    if not plan:
        raise HTTPException(status_code=404, detail="inspection plan not found")
    ir = inspection_service.run_plan(db, plan)
    return inspection_service.run_to_dict(ir)


@router.get("/inspections/runs")
def list_inspection_runs(limit: int = Query(50, ge=1, le=200), db: Session = Depends(get_db)):
    rows = db.query(InspectionRun).order_by(InspectionRun.id.desc()).limit(limit).all()
    return {"runs": [inspection_service.run_to_dict(r) for r in rows]}


@router.post("/inspections/run-due", dependencies=W)
def run_due_inspections(db: Session = Depends(get_db)):
    return inspection_service.run_due(db)


# ================= 知识检索 =================
@router.get("/knowledge/search")
def knowledge_search(q: str = "", limit: int = Query(8, ge=1, le=50), db: Session = Depends(get_db)):
    return knowledge_service.search(db, q, limit)


_KB_CHAT_HITS: dict[str, list[float]] = {}
_KB_CHAT_LOCK = threading.Lock()


def _kb_chat_rate_ok(ip: str) -> bool:
    """知识库 AI 问答频控：每 IP 10 分钟内最多 kb_ai_max_per_10min 次。"""
    now = time.time()
    window = 600.0
    limit = max(1, int(settings.kb_ai_max_per_10min))
    with _KB_CHAT_LOCK:
        arr = [t for t in _KB_CHAT_HITS.get(ip, []) if now - t < window]
        if len(arr) >= limit:
            _KB_CHAT_HITS[ip] = arr
            return False
        arr.append(now)
        _KB_CHAT_HITS[ip] = arr
        return True


class KnowledgeChatIn(BaseModel):
    q: str
    history: list[dict] | None = None


@router.post("/knowledge/chat", dependencies=[Depends(require_role("viewer"))])
def knowledge_chat(body: KnowledgeChatIn, request: Request, db: Session = Depends(get_db)):
    q = (body.q or "").strip()
    if not q:
        raise HTTPException(status_code=422, detail="q 不能为空")
    if len(q) > 500:
        raise HTTPException(status_code=422, detail="q 最长 500 字")
    history = (body.history or [])[-10:]
    if not settings.kb_ai_enabled:
        raise HTTPException(status_code=503, detail="AI 问答未启用（KB_AI_ENABLED=false）")
    ip = (request.headers.get("x-real-ip") or (request.client.host if request.client else "") or "").strip()
    if not _kb_chat_rate_ok(ip):
        try:
            audit("knowledge.chat_rate_limited", ip, detail=f"q={q[:60]}")
        except Exception:
            pass
        raise HTTPException(status_code=429, detail="AI 问答请求过于频繁，请稍后再试")
    r = knowledge_service.answer(db, q, history)
    try:
        audit("knowledge.chat", "", detail=f"ok={r.get('ok')} citations={len(r.get('citations') or [])} q={q[:60]}")
    except Exception:
        pass
    return r


# ================= IM 快捷操作（双向交互） =================
@router.get("/incidents/{incident_id}/im-links", dependencies=W)
def im_links(incident_id: int, db: Session = Depends(get_db)):
    inc = db.get(Incident, incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="incident not found")
    if inc.silenced:
        raise HTTPException(status_code=400, detail="事件已静默，不生成 IM 快捷操作链接")
    return im_service.build_links(incident_id)


def _im_page(title: str, message: str, extra: str = "", status_code: int = 200) -> HTMLResponse:
    body = (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)} · AIOps Artisan</title>"
        "<style>body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;background:#0a0e15;color:#e9eff7;display:flex;min-height:100vh;align-items:center;justify-content:center}"
        ".card{background:#111926;border:1px solid #1e2a3b;border-radius:16px;padding:28px 32px;width:min(460px,calc(100vw - 32px));box-sizing:border-box}"
        "h1{font-size:19px;margin:0 0 10px}p{color:#b4c1d1;line-height:1.7;margin:0}"
        "label{display:block;font-size:12px;color:#7e8da2;margin:14px 0 6px}"
        "input{width:100%;box-sizing:border-box;background:#0e141d;border:1px solid #1e2a3b;border-radius:8px;color:#e9eff7;padding:9px 10px;font-size:14px}"
        "button{margin-top:16px;width:100%;height:38px;border:0;border-radius:8px;font-weight:700;font-size:14px;cursor:pointer;background:#e8703a;color:#0b0f16}</style></head>"
        f'<body><div class="card"><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>{extra}</div></body></html>'
    )
    return HTMLResponse(body, status_code=status_code)


@router.get("/incidents/{incident_id}/im-action")
def im_action_page(incident_id: int, action: str = "", token: str = "", db: Session = Depends(get_db)):
    ok, err = im_service.verify_token(incident_id, action, token)
    if not ok:
        return _im_page("链接无效", f"操作链接校验失败：{err}（可能已过期）", status_code=403)
    if action not in im_service.VALID_ACTIONS:
        return _im_page("参数错误", "action 必须是 ack 或 resolve", status_code=400)
    if im_service.token_used(db, token):
        return _im_page("链接已使用", "该快捷操作链接已处理过，不可重复提交。", status_code=409)
    inc = db.get(Incident, incident_id)
    if not inc:
        return _im_page("事件不存在", f"Incident #{incident_id} not found", status_code=404)
    label = im_service.ACTION_LABEL.get(action, action)
    form = (
        f'<p>事件 #{inc.id}：{html.escape(inc.title)}（{html.escape(inc.service)} · {inc.status}）</p>'
        f'<form method="post" action="/api/incidents/{incident_id}/im-action/confirm">'
        f'<input type="hidden" name="action" value="{html.escape(action)}" />'
        f'<input type="hidden" name="token" value="{html.escape(token)}" />'
        '<label for="actor">操作人（必填）</label>'
        '<input id="actor" name="actor" required placeholder="姓名 / 工号" autocomplete="off" />'
        f'<button type="submit">确认{html.escape(label)}</button></form>'
    )
    return _im_page(f"IM 快捷操作 · {label}", "请确认操作人后提交", form)


@router.post("/incidents/{incident_id}/im-action/confirm")
async def im_action_confirm(incident_id: int, request: Request, db: Session = Depends(get_db)):
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        data = await request.json()
    else:
        data = dict(await request.form())
    action = str(data.get("action") or "")
    token = str(data.get("token") or "")
    actor = str(data.get("actor") or "").strip()
    ok, err = im_service.verify_token(incident_id, action, token)
    if not ok:
        return _im_page("链接无效", f"操作链接校验失败：{err}", status_code=403)
    inc = db.get(Incident, incident_id)
    if not inc:
        return _im_page("事件不存在", "not found", status_code=404)
    if not actor:
        return _im_page("缺少操作人", "必须填写操作人后才能提交。", status_code=400)
    if im_service.token_used(db, token):
        return _im_page("链接已使用", "该快捷操作链接已处理过，不可重复提交。", status_code=409)
    try:
        title, msg = im_service.apply_action(db, inc, action, actor)
    except ValueError as e:
        return _im_page("无法操作", str(e), status_code=409)
    im_service.mark_token_used(db, incident_id, action, token)
    return _im_page(title, msg)


# ================= 周期运行报告（Markdown / PDF） =================
@router.get("/reports/periodic")
def periodic_report(days: int = Query(7, ge=1, le=365), db: Session = Depends(get_db)):
    return report_service.build_periodic(db, days)


@router.get("/reports/periodic/export")
def periodic_report_export(days: int = Query(7, ge=1, le=365), format: str = "pdf", db: Session = Depends(get_db)):
    rep = report_service.build_periodic(db, days)
    if format == "md":
        return Response(content=rep["markdown"], media_type="text/markdown; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="aiops-periodic-{days}d.md"'})
    if format != "pdf":
        raise HTTPException(status_code=400, detail="format 仅支持 pdf / md")
    try:
        pdf = report_service.render_pdf(rep["markdown"])
    except RuntimeError as e:
        raise HTTPException(status_code=501, detail=str(e))
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="aiops-periodic-{days}d.pdf"'})
