"""运维指令路由：白名单模板 / 发起执行 / 审批 / 回调 / 演示闭环。"""
import hashlib
import html
import json
import threading

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.db import get_db
from app.core.security import require_token, audit, require_role
from app.core.config import settings as _settings
from app.models.models import OpsRun, UsedCallbackSig
from app.services import executor_service, ops_service as svc, risk_approval

router = APIRouter()
_CONFIRM_LOCK = threading.Lock()


class OpsRunIn(BaseModel):
    template_id: str
    target: str
    params: dict | None = None
    incident_id: int | None = None
    requested_by: str | None = None
    dry_run: bool = False


class OpsApproveIn(BaseModel):
    approved_by: str | None = None
    comment: str | None = None


class OpsRejectIn(BaseModel):
    rejected_by: str | None = None
    reason: str | None = None


def _get_run(db: Session, run_id: int) -> OpsRun:
    run = db.get(OpsRun, run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Ops run not found")
    return run


def _decision_page(title: str, message: str, status_code: int = 200, extra_html: str = "") -> HTMLResponse:
    body = (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(title)} · AIOps Artisan</title>"
        "<style>body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;background:#0a0e15;"
        "color:#e9eff7;display:flex;min-height:100vh;align-items:center;justify-content:center}"
        ".card{background:#111926;border:1px solid #1e2a3b;border-radius:16px;padding:28px 32px;width:min(480px,calc(100vw - 32px));box-sizing:border-box}"
        "h1{font-size:19px;margin:0 0 10px}p{color:#b4c1d1;line-height:1.7;margin:0}"
        "label{display:block;font-size:12px;color:#7e8da2;margin:14px 0 6px}"
        "input{width:100%;box-sizing:border-box;background:#0e141d;border:1px solid #1e2a3b;border-radius:8px;color:#e9eff7;padding:9px 10px;font-size:14px}"
        "button{margin-top:16px;width:100%;height:38px;border:0;border-radius:8px;font-weight:700;font-size:14px;cursor:pointer}"
        ".ok{background:#e8703a;color:#0b0f16}.no{background:#f26b63;color:#0b0f16;margin-top:8px}"
        ".hint{font-size:12px;color:#7e8da2;margin-top:10px}pre{background:#0e141d;border:1px solid #1e2a3b;border-radius:8px;padding:10px;font-size:12px;overflow:auto;color:#c6d3e3}</style></head>"
        f"<body><div class=\"card\"><h1>{html.escape(title)}</h1><p>{html.escape(message)}</p>{extra_html}</div></body></html>"
    )
    return HTMLResponse(body, status_code=status_code)


def _confirm_form(run: OpsRun, decision: str, token: str) -> str:
    label = "确认通过并执行" if decision == "approve" else "确认驳回"
    btn_cls = "ok" if decision == "approve" else "no"
    whitelist = [x.strip() for x in (settings.risk_approval_approvers or "").split(",") if x.strip()]
    hint = ("需白名单内审批人（" + "、".join(whitelist) + "）") if whitelist else "当前未配置审批人白名单，填写你的身份标识即可（会记录 IP / UA）"
    return (
        f"<p>指令 #{run.id}：{html.escape(run.name)}（{html.escape(run.type)} · risk={html.escape(run.risk)}）</p>"
        f"<p>目标：{html.escape(run.target)} · 发起人：{html.escape(run.requested_by or '-')}</p>"
        f"<pre>{html.escape(run.command_rendered or run.template_id)}</pre>"
        f"<p class=\"hint\">{hint}</p>"
        f"<form method=\"post\" action=\"/api/ops/runs/{run.id}/risk-approval/confirm\">"
        f"<input type=\"hidden\" name=\"decision\" value=\"{html.escape(decision)}\" />"
        f"<input type=\"hidden\" name=\"token\" value=\"{html.escape(token)}\" />"
        "<label for=\"approver\">审批人标识（必填）</label>"
        "<input id=\"approver\" name=\"approver\" required placeholder=\"姓名 / 工号 / 手机号\" autocomplete=\"off\" />"
        "<label for=\"comment\">备注（可选）</label>"
        "<input id=\"comment\" name=\"comment\" placeholder=\"审批意见\" autocomplete=\"off\" />"
        f"<button class=\"{btn_cls}\" type=\"submit\">{label}</button>"
        "</form>"
    )


@router.get("/ops/commands")
def list_ops_commands():
    return {"commands": svc.load_templates()}


@router.post("/ops/runs", dependencies=[Depends(require_role("operator"))])
def create_ops_run(body: OpsRunIn, db: Session = Depends(get_db)):
    requested_by = (body.requested_by or "").strip() or settings.operator_name
    try:
        run = svc.create_run(db, body.template_id, body.target, body.params, requested_by, body.incident_id, dry_run=body.dry_run)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    out = svc.run_to_dict(run)
    out["output_preview"] = (run.output or "")[:300]
    return out


@router.get("/ops/runs")
def list_ops_runs(status: str | None = None, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  response: Response = None, db: Session = Depends(get_db)):
    q = db.query(OpsRun)
    if status:
        q = q.filter(OpsRun.status == status)
    total = q.count()
    rows = q.order_by(OpsRun.id.desc()).offset(offset).limit(limit).all()
    if response is not None:
        response.headers["X-Total-Count"] = str(total)
    return {"runs": [svc.run_to_dict(r) for r in rows], "total": total}


@router.get("/ops/runs/{run_id}")
def get_ops_run(run_id: int, db: Session = Depends(get_db)):
    return svc.run_to_dict(_get_run(db, run_id))


@router.post("/ops/runs/{run_id}/approve", dependencies=[Depends(require_role("operator"))])
def approve_ops_run(run_id: int, body: OpsApproveIn, db: Session = Depends(get_db)):
    run = _get_run(db, run_id)
    try:
        run = svc.approve_run(db, run, (body.approved_by or "").strip() or settings.operator_name, (body.comment or "").strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return svc.run_to_dict(run)


@router.post("/ops/runs/{run_id}/reject", dependencies=[Depends(require_role("operator"))])
def reject_ops_run(run_id: int, body: OpsRejectIn, db: Session = Depends(get_db)):
    run = _get_run(db, run_id)
    try:
        run = svc.reject_run(db, run, (body.rejected_by or "").strip() or settings.operator_name, (body.reason or "").strip())
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return svc.run_to_dict(run)


@router.post("/ops/runs/{run_id}/demo-approve", dependencies=[Depends(require_role("operator"))])
def demo_approve_ops_run(run_id: int, db: Session = Depends(get_db)):
    """演示闭环：未配置通知渠道（IM 消息未发出）时模拟 IM 审批；已发出则拒绝。"""
    run = _get_run(db, run_id)
    try:
        run = svc.demo_approve(db, run)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return svc.run_to_dict(run)


@router.get("/ops/runs/{run_id}/risk-approval")
def ops_risk_approval_page(run_id: int, decision: str = "", token: str = "", db: Session = Depends(get_db)):
    run = _get_run(db, run_id)
    ok, err = risk_approval.verify_token(run_id, token, ns="ops-risk")
    if not ok:
        return _decision_page("链接无效", f"审批链接校验失败：{err}（可能已过期或密钥已轮换）", status_code=403)
    if decision not in ("approve", "reject"):
        return _decision_page("参数错误", "decision 必须是 approve 或 reject", status_code=400)
    ra = dict(run.risk_approval or {})
    if ra.get("token_used"):
        return _decision_page("链接已使用", f"该审批链接已处理过（{ra.get('decided_by') or '-'}），不可重复提交。", status_code=409)
    if run.status != "pending_approval":
        return _decision_page("无需处理", f"指令 #{run.id} 当前状态为 {run.status}，没有待审批的高危指令。")
    return _decision_page(
        "⚠️ 高危运维指令审批" if decision == "approve" else "高危运维指令驳回",
        f"请确认你正在处理指令 #{run.id} 的审批。", extra_html=_confirm_form(run, decision, token),
    )


@router.post("/ops/runs/{run_id}/risk-approval/confirm")
async def ops_risk_approval_confirm(run_id: int, request: Request, db: Session = Depends(get_db)):
    ct = (request.headers.get("content-type") or "").lower()
    if "application/json" in ct:
        data = await request.json()
    else:
        data = dict(await request.form())
    decision = str(data.get("decision") or "")
    token = str(data.get("token") or "")
    approver = str(data.get("approver") or "").strip()
    comment = str(data.get("comment") or "").strip()[:300]
    ok, err = risk_approval.verify_token(run_id, token, ns="ops-risk")
    if not ok:
        return _decision_page("链接无效", f"审批链接校验失败：{err}", status_code=403)
    if decision not in ("approve", "reject"):
        return _decision_page("参数错误", "decision 必须是 approve 或 reject", status_code=400)
    if not approver:
        return _decision_page("缺少审批人", "必须填写审批人标识后才能提交。", status_code=400)
    whitelist = [x.strip().lower() for x in (settings.risk_approval_approvers or "").split(",") if x.strip()]
    if whitelist and approver.lower() not in whitelist:
        audit("ops.risk_approval_denied", str(run_id), detail=f"approver={approver} not in whitelist")
        return _decision_page("无审批权限", f"审批人「{approver}」不在白名单内，请联系管理员。", status_code=403)
    run = _get_run(db, run_id)
    ip = request.client.host if request.client else ""
    ua = request.headers.get("user-agent", "")
    try:
        with _CONFIRM_LOCK:
            db.refresh(run)
            title, msg = svc.apply_risk_decision(db, run, decision, approver, comment, ip, ua)
    except ValueError as e:
        return _decision_page("无法处理", str(e), status_code=409)
    return _decision_page(title, msg)


@router.post("/ops/runs/{run_id}/callback")
async def ops_run_callback(run_id: int, request: Request, x_signature: str | None = Header(default=None),
                           db: Session = Depends(get_db)):
    """外部执行器回调（SSH / Ansible / AWX 等）：HMAC 验签后回写输出与状态。"""
    body = await request.body()
    if settings.remediation_signing_secret:
        if not executor_service.verify(settings.remediation_signing_secret, body, x_signature):
            raise HTTPException(status_code=401, detail="invalid signature")
        sig_key = hashlib.sha256(str(x_signature).strip().lower().encode()).hexdigest()
        if db.get(UsedCallbackSig, sig_key):
            raise HTTPException(status_code=409, detail="replayed callback signature")
        db.add(UsedCallbackSig(sig=sig_key))
        db.commit()
    try:
        payload = json.loads(body or b"{}")
    except Exception:
        raise HTTPException(status_code=400, detail="invalid json")
    run = _get_run(db, run_id)
    try:
        run = svc.complete_from_callback(db, run, payload)
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return svc.run_to_dict(run)
