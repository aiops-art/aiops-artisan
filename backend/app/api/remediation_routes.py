"""故障自愈路由：计划生成 / 审批 / 驳回 / 结果回填 / M3 外部执行通道投递与回调。"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.security import require_token, audit, require_role, ROLE_LEVELS, CURRENT_ROLE
from app.models.models import Incident, RemediationPlan, RemediationAction
from app.schemas.schemas import RemediationPlanIn, ApproveIn, RejectIn, RecordResultIn
from app.services import executor_service, notifier, precheck_service, remediation_service as svc, risk_approval

import threading
router = APIRouter()
_RA_CONFIRM_LOCK = threading.Lock()


def _plan_full(db: Session, plan: RemediationPlan) -> dict:
    actions = db.query(RemediationAction).filter(RemediationAction.plan_id == plan.id).order_by(RemediationAction.seq).all()
    return svc.plan_to_dict(plan, actions)


def _get_plan(db: Session, plan_id: int) -> RemediationPlan:
    plan = db.get(RemediationPlan, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="Remediation plan not found")
    return plan


@router.post("/remediation/plans", dependencies=[Depends(require_role("operator"))])
def create_remediation_plan(payload: RemediationPlanIn, db: Session = Depends(get_db)):
    """生成自愈计划（L0 建议 / L1 受控执行由 REMEDIATION_MODE 控制）。"""
    try:
        plan = svc.generate_plan(db, incident_id=payload.incident_id, asset_ids=payload.asset_ids,
                                 issue=payload.issue, prompt=payload.prompt, created_by=settings.operator_name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit("remediation.plan", str(plan.id),
          detail=f"mode={plan.mode} status={plan.status} incident={plan.incident_id} fallback={plan.fallback}")
    return _plan_full(db, plan)


@router.get("/remediation/plans")
def list_remediation_plans(status: str | None = None, incident_id: int | None = None,
                           limit: int = 100, offset: int = 0, response: Response = None,
                           db: Session = Depends(get_db)):
    q = db.query(RemediationPlan)
    if status:
        q = q.filter(RemediationPlan.status == status)
    if incident_id:
        q = q.filter(RemediationPlan.incident_id == incident_id)
    total = q.count()
    if response is not None:
        response.headers["X-Total-Count"] = str(total)
    plans = q.order_by(RemediationPlan.id.desc()).offset(max(offset, 0)).limit(min(max(limit, 1), 200)).all()
    order = {"complete": 0, "pending": 1}
    out = []
    for p in plans:
        acts = db.query(RemediationAction).filter(RemediationAction.plan_id == p.id).all()
        risks = [a.risk for a in acts]
        max_risk = "high" if "high" in risks else ("medium" if "medium" in risks else "low")
        out.append({
            "id": p.id, "incident_id": p.incident_id, "asset_id": p.asset_id, "title": p.title,
            "mode": p.mode, "status": p.status, "created_by": p.created_by,
            "created_at": p.created_at.isoformat() if p.created_at else None,
            "action_count": len(acts), "max_risk": max_risk,
            "summary": p.summary,
        })
    # 待审批 / 待处理优先
    prio = {"pending_approval": 0, "approved": 1, "executing": 2, "draft": 3, "failed": 4, "succeeded": 5, "rejected": 6, "cancelled": 7}
    out.sort(key=lambda x: (prio.get(x["status"], 9), -x["id"]))
    return out


@router.get("/remediation/plans/{plan_id}")
def get_remediation_plan(plan_id: int, db: Session = Depends(get_db)):
    return _plan_full(db, _get_plan(db, plan_id))


def _dispatch_actions(db: Session, plan: RemediationPlan, actions: list[RemediationAction],
                      event: str = "remediation.execute") -> dict:
    """投递一组已批准动作到外部执行器（M3）：先跑真实预检，fail 的动作拦截转人工。"""
    if not actions:
        return {"sent": False, "reason": "no actions"}
    pre = precheck_service.run_for_actions(db, plan, actions)
    dispatchable, blocked = precheck_service.split_by_precheck(pre, actions)
    if blocked:
        for a in blocked:
            a.status = "manual_required"
            detail = "；".join(c["detail"] for c in pre[str(a.id)]["checks"] if c["status"] == "fail")
            a.output = (a.output + "\n" if a.output else "") + f"预检未通过，已转人工：{detail}"
        result = dict(plan.result or {})
        result["precheck_blocked"] = [a.id for a in blocked]
        plan.result = result
        db.commit()
        audit("remediation.precheck_blocked", str(plan.id), detail=f"actions={[a.id for a in blocked]} detail={detail[:120]}")
    if not dispatchable:
        return {"sent": False, "reason": "all actions blocked by precheck", "blocked": [a.id for a in blocked]}
    actions = dispatchable
    out_payload = {
        "event": event,
        "plan_id": plan.id, "incident_id": plan.incident_id,
        "title": plan.title, "approved_by": plan.approved_by,
        "callback_url": f"/api/remediation/plans/{plan.id}/callback",
        "actions": [{
            "id": a.id, "seq": a.seq, "action_key": a.action_key, "action_name": a.action_name,
            "target": a.target, "risk": a.risk, "params": a.params, "rollback": a.rollback,
        } for a in actions],
    }
    return executor_service.dispatch_execution(plan.id, out_payload)


def _actions_of(db: Session, plan_id: int) -> list[RemediationAction]:
    return db.query(RemediationAction).filter(RemediationAction.plan_id == plan_id).order_by(RemediationAction.seq).all()


def _risk_approval_request(db: Session, plan: RemediationPlan, high: list[RemediationAction]) -> dict:
    """给高危动作生成签名审批链接并通过通知渠道推送（飞书/钉钉/企微等）。"""
    token = risk_approval.make_token(plan.id)
    approve_url, reject_url = risk_approval.build_urls(plan.id, token)
    plan_dict = {"id": plan.id, "title": plan.title, "incident_id": plan.incident_id, "mode": plan.mode}
    act_dicts = [{"seq": a.seq, "risk": a.risk, "action_name": a.action_name, "target": a.target, "reason": a.reason}
                 for a in high]
    sent = notifier.notify_risk_approval(plan_dict, act_dicts, approve_url, reject_url,
                                         ttl_minutes=settings.risk_approval_ttl_minutes, db=db)
    return {
        "status": "pending", "channel": sent.get("provider"), "sent": bool(sent.get("sent")),
        "reason": sent.get("reason") or sent.get("error"),
        "requested_at": datetime.utcnow().isoformat(),
        "high_risk_action_ids": [a.id for a in high],
    }


def _require_admin_for_high_risk(db: Session, plan: RemediationPlan):
    acts = _actions_of(db, plan.id)
    has_high = any((a.risk == "high" or not a.executable) and a.status in ("pending", "manual_required") for a in acts)
    if has_high:
        role = CURRENT_ROLE.get() or ("admin" if not settings.auth_enabled else "viewer")
        if ROLE_LEVELS.get(role,0) < ROLE_LEVELS["admin"]:
            raise HTTPException(status_code=403, detail="包含高危/非白名单动作，仅 admin 可审批/执行")


@router.post("/remediation/plans/{plan_id}/approve", dependencies=[Depends(require_role("operator"))])
def approve_remediation_plan(plan_id: int, payload: ApproveIn, db: Session = Depends(get_db)):
    plan = _get_plan(db, plan_id)
    from app.services import change_window_service
    _inc = db.get(Incident, plan.incident_id) if getattr(plan, "incident_id", None) else None
    if plan.mode == "executable" and not plan.incident_id:
        raise HTTPException(status_code=400, detail="L1 可执行计划必须绑定 incident_id")
    _require_admin_for_high_risk(db, plan)
    _ok, _why = change_window_service.check_write_allowed(db, _inc.service if _inc else None)
    if not _ok:
        audit("remediation.blocked_window", str(plan_id), detail=_why[:200], result="blocked")
        raise HTTPException(status_code=409, detail=_why)
    before = {"status": plan.status}
    try:
        svc.approve_plan(db, plan, approved_by=payload.approved_by)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit("remediation.approve", str(plan_id), detail=f"by={payload.approved_by} comment={payload.comment}"[:200],
          before=before, after={"status": plan.status, "approved_by": plan.approved_by})
    # L1 受控执行：常规动作按审批结果投递；高危动作必须走 IM 人工审批后才能继续
    if plan.mode == "executable":
        acts = _actions_of(db, plan.id)
        high_risk = [a for a in acts if a.risk == "high" and a.status == "manual_required"]
        exec_ready = [a for a in acts if a.status == "approved"]
        result = dict(plan.result or {})
        if high_risk:
            result["risk_approval"] = _risk_approval_request(db, plan, high_risk)
            audit("remediation.risk_approval_requested", str(plan_id),
                  detail=f"high={[a.id for a in high_risk]} sent={result['risk_approval'].get('sent')}")
        if exec_ready and settings.remediation_executor_url:
            risk_ra = result.get("risk_approval")
            dispatch = _dispatch_actions(db, plan, exec_ready)
            result = dict(plan.result or {})  # 预检结果/拦截记录由 _dispatch_actions 写入，重新读取避免覆盖
            if risk_ra is not None:
                result["risk_approval"] = risk_ra
            result["dispatch"] = dispatch
            if dispatch.get("sent"):
                plan.status = "executing"
                audit("remediation.dispatch", str(plan_id), detail=f"status_code={dispatch.get('status_code')} actions={[a.id for a in exec_ready]}")
            else:
                audit("remediation.dispatch_failed", str(plan_id), detail=str(dispatch)[:200])
        plan.result = result
        db.commit()
    return _plan_full(db, plan)


def _decision_page(title: str, message: str, status_code: int = 200, extra_html: str = "") -> HTMLResponse:
    html = (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{title} · AIOps Artisan</title>"
        "<style>body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;background:#0a0e15;"
        "color:#e9eff7;display:flex;min-height:100vh;align-items:center;justify-content:center}"
        ".card{background:#111926;border:1px solid #1e2a3b;border-radius:16px;padding:28px 32px;width:min(460px,calc(100vw - 32px));box-sizing:border-box}"
        "h1{font-size:19px;margin:0 0 10px}p{color:#b4c1d1;line-height:1.7;margin:0}"
        "label{display:block;font-size:12px;color:#7e8da2;margin:14px 0 6px}"
        "input{width:100%;box-sizing:border-box;background:#0e141d;border:1px solid #1e2a3b;border-radius:8px;color:#e9eff7;padding:9px 10px;font-size:14px}"
        "button{margin-top:16px;width:100%;height:38px;border:0;border-radius:8px;font-weight:700;font-size:14px;cursor:pointer}"
        ".ok{background:#e8703a;color:#0b0f16}.no{background:#f26b63;color:#0b0f16;margin-top:8px}"
        ".hint{font-size:12px;color:#7e8da2;margin-top:10px}</style></head>"
        f"<body><div class=\"card\"><h1>{title}</h1><p>{message}</p>{extra_html}</div></body></html>"
    )
    return HTMLResponse(html, status_code=status_code)


def _confirm_form(plan_id: int, decision: str, token: str, plan: RemediationPlan, high: list[RemediationAction]) -> str:
    act_lis = "".join(
        f"<li>{a.seq}. [{a.risk.upper()}] {a.action_name} · 目标 {a.target}</li>" for a in high
    )
    whitelist = [x.strip() for x in (settings.risk_approval_approvers or "").split(",") if x.strip()]
    hint = ("需白名单内审批人（" + "、".join(whitelist) + "）") if whitelist else "当前未配置审批人白名单，填写你的身份标识即可（会记录 IP / UA）"
    label = "确认通过" if decision == "approve" else "确认驳回"
    btn_cls = "ok" if decision == "approve" else "no"
    return (
        f"<p>计划 #{plan.id}：{plan.title}</p>"
        f"<ul style=\"color:#b4c1d1;line-height:1.8;font-size:13px\">{act_lis}</ul>"
        f"<p class=\"hint\">{hint}</p>"
        f"<form method=\"post\" action=\"/api/remediation/plans/{plan_id}/risk-approval/confirm\">"
        f"<input type=\"hidden\" name=\"decision\" value=\"{decision}\" />"
        f"<input type=\"hidden\" name=\"token\" value=\"{token}\" />"
        "<label for=\"approver\">审批人标识（必填）</label>"
        "<input id=\"approver\" name=\"approver\" required placeholder=\"姓名 / 工号 / 手机号\" autocomplete=\"off\" />"
        "<label for=\"comment\">备注（可选）</label>"
        "<input id=\"comment\" name=\"comment\" placeholder=\"审批意见\" autocomplete=\"off\" />"
        f"<button class=\"{btn_cls}\" type=\"submit\">{label}</button>"
        "</form>"
    )


def _apply_risk_decision(db: Session, plan: RemediationPlan, decision: str, approver: str,
                         comment: str, ip: str, ua: str) -> tuple[str, str]:
    """执行 IM 人工审批决定（approve / reject），返回 (标题, 说明)。"""
    result = dict(plan.result or {})
    ra = dict(result.get("risk_approval") or {})
    high_ids = set(ra.get("high_risk_action_ids") or [])
    pending_high = [a for a in _actions_of(db, plan.id)
                    if a.risk == "high" and a.status == "manual_required" and (not high_ids or a.id in high_ids)]
    now = datetime.utcnow()
    if decision == "approve":
        from app.services import change_window_service
        _inc = db.get(Incident, plan.incident_id) if getattr(plan, "incident_id", None) else None
        _ok, _why = change_window_service.check_write_allowed(db, _inc.service if _inc else None)
        if not _ok:
            raise ValueError(_why)
        for a in pending_high:
            a.status = "approved"
            a.started_at = a.started_at or now
        ra.update({"status": "approved", "decided_at": now.isoformat(), "decided_by": approver,
                   "comment": comment, "decided_ip": ip, "decided_ua": (ua or "")[:200], "token_used": True})
        result["risk_approval"] = ra
        dispatch = None
        plan.result = result
        db.commit()
        if settings.remediation_executor_url:
            dispatch = _dispatch_actions(db, plan, pending_high, event="remediation.execute.high_risk")
            result = dict(plan.result or {})
            result["risk_approval"] = ra
            result["risk_approval_dispatch"] = dispatch
            if dispatch.get("sent") and plan.status in ("approved", "pending_approval"):
                plan.status = "executing"
        plan.result = result
        db.commit()
        audit("remediation.risk_approval_approved", str(plan.id),
              detail=f"actions={[a.id for a in pending_high]} by={approver} ip={ip} dispatched={bool(dispatch and dispatch.get('sent'))}")
        msg = f"计划 #{plan.id} 的高危动作已批准" + ("，并已投递外部执行器。" if dispatch and dispatch.get("sent") else "，待执行器处理或人工执行。")
        return "高危动作已通过", msg
    for a in pending_high:
        a.status = "skipped"
    ra.update({"status": "rejected", "decided_at": now.isoformat(), "decided_by": approver,
               "comment": comment, "decided_ip": ip, "decided_ua": (ua or "")[:200], "token_used": True})
    result["risk_approval"] = ra
    plan.result = result
    rows = _actions_of(db, plan.id)
    if any(a.status == "failed" for a in rows):
        plan.status = "failed"
    elif all(a.status in ("done", "skipped", "manual_required") for a in rows):
        plan.status = "rejected"
        plan.rejected_reason = plan.rejected_reason or f"高危动作审批被驳回（{approver}）"
        plan.rejected_by = approver
    db.commit()
    audit("remediation.risk_approval_rejected", str(plan.id),
          detail=f"actions={[a.id for a in pending_high]} by={approver} ip={ip}")
    return "高危动作已驳回", f"计划 #{plan.id} 的高危动作已被 {approver} 驳回，不会执行。"


def _already_done_page(plan: RemediationPlan) -> HTMLResponse:
    ra = (plan.result or {}).get("risk_approval") or {}
    st = ra.get("status")
    if st == "approved":
        return _decision_page("已处理", f"计划 #{plan.id} 的高危动作已通过（{ra.get('decided_by') or '已审批'}），审批链接已失效。")
    if st == "rejected":
        return _decision_page("已处理", f"计划 #{plan.id} 的高危动作已驳回（{ra.get('decided_by') or '已审批'}），审批链接已失效。")
    return _decision_page("无需处理", f"计划 #{plan.id} 当前没有待审批的高危动作（可能已处理过）。")


@router.get("/remediation/plans/{plan_id}/risk-approval")
def risk_approval_page(plan_id: int, decision: str = "", token: str = "", db: Session = Depends(get_db)):
    """IM 审批链接入口：先展示确认表单（要求填写审批人），POST /risk-approval/confirm 才生效。"""
    ok, err = risk_approval.verify_token(plan_id, token)
    if not ok:
        return _decision_page("链接无效", f"审批链接校验失败：{err}（可能已过期或密钥已轮换）", status_code=403)
    if decision not in ("approve", "reject"):
        return _decision_page("参数错误", "decision 必须是 approve 或 reject", status_code=400)
    plan = _get_plan(db, plan_id)
    ra = dict((plan.result or {}).get("risk_approval") or {})
    high_ids = set(ra.get("high_risk_action_ids") or [])
    pending_high = [a for a in _actions_of(db, plan.id)
                    if a.risk == "high" and a.status == "manual_required" and (not high_ids or a.id in high_ids)]
    if ra.get("token_used") or not pending_high:
        return _already_done_page(plan)
    title = "确认通过高危动作" if decision == "approve" else "确认驳回高危动作"
    msg = "请核对高危动作后填写审批人确认。"
    return _decision_page(title, msg, extra_html=_confirm_form(plan_id, decision, token, plan, pending_high))


@router.post("/remediation/plans/{plan_id}/risk-approval/confirm")
async def risk_approval_confirm(plan_id: int, request: Request, db: Session = Depends(get_db)):
    """提交人工审批确认（表单或 JSON）：校验 token + 一次性 + 审批人白名单，然后执行决定。"""
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        data = await request.json()
    else:
        form = await request.form()
        data = dict(form)
    decision = str(data.get("decision") or "")
    token = str(data.get("token") or "")
    approver = str(data.get("approver") or "").strip()
    comment = str(data.get("comment") or "").strip()[:300]
    ok, err = risk_approval.verify_token(plan_id, token)
    if not ok:
        return _decision_page("链接无效", f"审批链接校验失败：{err}", status_code=403)
    if decision not in ("approve", "reject"):
        return _decision_page("参数错误", "decision 必须是 approve 或 reject", status_code=400)
    if not approver:
        return _decision_page("缺少审批人", "必须填写审批人标识后才能提交。", status_code=400)
    # 高危审批：有登录会话时要求 admin；IM 签名链接无会话时必须命中审批人白名单（R2 控制）
    role = CURRENT_ROLE.get()
    whitelist = [x.strip().lower() for x in (settings.risk_approval_approvers or "").split(",") if x.strip()]
    if role:
        if ROLE_LEVELS.get(role,0) < ROLE_LEVELS["admin"]:
            audit("remediation.risk_approval_denied", str(plan_id), detail=f"approver={approver} role={role} need=admin", result="denied")
            return _decision_page("无审批权限", f"高危审批需要 admin 角色（当前 {role}）。", status_code=403)
    else:
        # 无会话（IM链接）场景：必须配置白名单并命中，避免匿名签名链接被转发滥用
        if not whitelist:
            audit("remediation.risk_approval_denied", str(plan_id), detail="no session and no approver whitelist", result="denied")
            return _decision_page("无审批权限", "高危审批未配置审批人白名单（RISK_APPROVAL_APPROVERS），拒绝无会话审批。", status_code=403)
    if whitelist and approver.lower() not in whitelist:
        audit("remediation.risk_approval_denied", str(plan_id), detail=f"approver={approver} not in whitelist", result="denied")
        return _decision_page("无审批权限", f"审批人「{approver}」不在白名单内，请联系管理员。", status_code=403)
    plan = _get_plan(db, plan_id)
    ra = dict((plan.result or {}).get("risk_approval") or {})
    if ra.get("token_used"):
        return _decision_page("链接已使用", f"该审批链接已处理过（{ra.get('decided_by') or '-'}），不可重复提交。", status_code=409)
    high_ids = set(ra.get("high_risk_action_ids") or [])
    pending_high = [a for a in _actions_of(db, plan.id)
                    if a.risk == "high" and a.status == "manual_required" and (not high_ids or a.id in high_ids)]
    if not pending_high:
        return _already_done_page(plan)
    ip = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    try:
        with _RA_CONFIRM_LOCK:
            db.refresh(plan)
            title, msg = _apply_risk_decision(db, plan, decision, approver, comment, ip, ua)
    except ValueError as e:
        return _decision_page("无法执行", str(e), status_code=409)
    return _decision_page(title, msg)


@router.post("/remediation/plans/{plan_id}/precheck", dependencies=[Depends(require_role("operator"))])
def run_plan_precheck(plan_id: int, db: Session = Depends(get_db)):
    """手动执行计划预检（不投递）：返回每个动作的预检项与结果。"""
    plan = _get_plan(db, plan_id)
    acts = _actions_of(db, plan.id)
    res = precheck_service.run_for_actions(db, plan, acts)
    audit("remediation.precheck", str(plan_id), detail=f"actions={len(acts)} results={ {k: v['status'] for k, v in res.items()} }"[:200])
    return {"plan_id": plan_id, "precheck": res}


@router.post("/remediation/plans/{plan_id}/callback")
async def remediation_callback(plan_id: int, request: Request, x_signature: str | None = Header(default=None),
                               db: Session = Depends(get_db)):
    """外部执行器回调执行结果（HMAC-SHA256 验签，头 X-Signature）。"""
    raw = await request.body()
    if not settings.remediation_signing_secret or not executor_service.verify(settings.remediation_signing_secret, raw, x_signature):
        audit("remediation.callback_denied", str(plan_id), detail="invalid signature", result="denied")
        raise HTTPException(status_code=401, detail="Invalid signature")
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON body")
    plan = _get_plan(db, plan_id)
    before={"status": plan.status}
    items = data.get("items") or []
    try:
        svc.record_result(db, plan, items, executed_by=(data.get("executed_by") or "external-executor"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit("remediation.callback", str(plan_id),
          detail=f"by={data.get('executed_by')} items={[(i.get('action_id'), i.get('status')) for i in items]}"[:200],
          before=before, after={"status": plan.status})
    return _plan_full(db, plan)


@router.post("/remediation/plans/{plan_id}/reject", dependencies=[Depends(require_role("operator"))])
def reject_remediation_plan(plan_id: int, payload: RejectIn, db: Session = Depends(get_db)):
    plan = _get_plan(db, plan_id)
    if not payload.reason.strip():
        raise HTTPException(status_code=400, detail="reason is required")
    before={"status": plan.status}
    try:
        svc.reject_plan(db, plan, rejected_by=payload.rejected_by, reason=payload.reason)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit("remediation.reject", str(plan_id), detail=f"by={payload.rejected_by} reason={payload.reason}"[:200],
          before=before, after={"status": plan.status, "reason": payload.reason})
    return _plan_full(db, plan)


@router.post("/remediation/plans/{plan_id}/record-result", dependencies=[Depends(require_role("operator"))])
def record_remediation_result(plan_id: int, payload: RecordResultIn, db: Session = Depends(get_db)):
    """回填执行结果（L0 建议模式：人工照做后回填；M3 外部执行通道回调复用同一逻辑）。"""
    plan = _get_plan(db, plan_id)
    items = [i.model_dump() for i in payload.items]
    try:
        svc.record_result(db, plan, items, executed_by=payload.executed_by)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    audit("remediation.record_result", str(plan_id),
          detail=f"by={payload.executed_by} items={[(i['action_id'], i['status']) for i in items]}"[:300])
    return _plan_full(db, plan)
