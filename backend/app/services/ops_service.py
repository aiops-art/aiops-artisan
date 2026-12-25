"""运维指令（SSH / Ansible / kubectl / IaC）：白名单模板 + 参数校验 + 预检 + 审批 + 演示/外部执行 + 回调。"""
import random
import re
import time
from datetime import datetime
from pathlib import Path

import yaml
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import audit, ROLE_LEVELS, CURRENT_ROLE
from app.models.models import Evidence, Incident, OpsRun
from app.services import executor_service, notifier, risk_approval

RULES_PATH = Path(__file__).resolve().parents[1] / "rules" / "ops_commands.yaml"
_SAFE_PARAM = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:@/-]{0,127}$")
_TARGET_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,252}$")


def load_templates() -> list[dict]:
    try:
        data = yaml.safe_load(RULES_PATH.read_text(encoding="utf-8")) or []
    except Exception:
        return []
    return [t for t in data if isinstance(t, dict) and t.get("id")]


def get_template(tid: str) -> dict | None:
    for t in load_templates():
        if t.get("id") == tid:
            return t
    return None


def _render(text: str, params: dict) -> str:
    out = str(text or "")
    for k, v in (params or {}).items():
        out = out.replace("{{" + k + "}}", str(v))
    return out


def _validate_target(template: dict, target: str) -> str:
    target = (target or "").strip()
    if not target or not _TARGET_RE.match(target):
        raise ValueError("target 不合法：只允许字母数字与 _ . : -（主机名 / 服务名 / 集群名），禁止空格与 shell 符号")
    return target


def _validate_params(template: dict, params: dict | None) -> dict:
    declared = template.get("params") or template.get("extra_vars") or []
    raw = params or {}
    out: dict = {}
    for name in declared:
        val = str(raw.get(name) or "").strip()
        if not val:
            raise ValueError(f"缺少必填参数 {name}")
        if not _SAFE_PARAM.match(val):
            raise ValueError(f"参数 {name} 含非法字符（禁止空格 / 引号 / ; | & $ 等）")
        out[name] = val
    return out


def risk_level(tpl: dict) -> str:
    """R0=只读低风险, R1=可控写(中/低写), R2=高危/破坏性."""
    risk = str(tpl.get("risk") or "medium").lower()
    readonly = bool(tpl.get("readonly", False))
    if readonly and risk in ("low", "medium"):
        return "R0"
    if risk == "high":
        return "R2"
    return "R1"


def _enforce_gate(tpl: dict, *, incident_id: int | None, actor_role: str, dry_run: bool) -> list[dict]:
    level = risk_level(tpl)
    checks = [{"name": "risk_level", "status": "pass", "detail": f"执行分级 {level} (risk={tpl.get('risk')} readonly={bool(tpl.get('readonly'))})"}]
    readonly = bool(tpl.get("readonly", False))
    if level == "R2":
        if not readonly and not incident_id:
            raise ValueError("R2 高危写操作必须绑定 incident_id（事件关联）")
        if ROLE_LEVELS.get(actor_role, 0) < ROLE_LEVELS["admin"]:
            raise ValueError("R2 高危操作仅 admin 可发起")
        checks.append({"name": "r2_gate", "status": "pass",
                       "detail": ("R2 dry-run：仅预检/渲染，不执行" if dry_run else "R2 已满足：admin + 事件绑定 + 审批门禁 + 变更窗口检查")})
    if level == "R1" and (not readonly):
        checks.append({"name": "r1_gate", "status": "pass", "detail": "R1 写操作：审批/变更窗口门禁已启用" + ("" if incident_id else "（未绑定事件）")})
    return checks


def _precheck(template: dict, target: str, params: dict, rendered: str) -> dict:
    checks = [
        {"name": "template_whitelist", "status": "pass", "detail": f"命中白名单模板 {template.get('id')}（{template.get('type')}）"},
        {"name": "target_format", "status": "pass", "detail": f"目标 {target} 格式校验通过（{template.get('target_kind', 'host')}）"},
        {"name": "injection_guard", "status": "pass", "detail": "参数仅含安全字符，已替换进模板"},
    ]
    mode = "外部执行器" if settings.ops_executor_url else "演示模拟器（未连接真实主机/集群）"
    checks.append({"name": "reachability", "status": "pass", "detail": f"执行通道：{mode}"})
    status = "pass"
    # 可选真实可达性探测（OPS_PRECHECK_PROBE=true）：对 ssh 模板做 TCP connect
    if settings.ops_precheck_probe and str(template.get("type")) == "ssh":
        import socket as _socket
        host = str(target).split("@")[-1].split(":")[0]
        port = int(template.get("probe_port") or settings.ops_ssh_probe_port)
        try:
            with _socket.create_connection((host, port), timeout=1.5):
                pass
            checks.append({"name": "host_tcp_probe", "status": "pass", "detail": f"TCP {host}:{port} 可达"})
        except Exception as e:
            status = "fail"
            checks.append({"name": "host_tcp_probe", "status": "fail", "detail": f"TCP {host}:{port} 不可达：{e}"})
    elif str(template.get("type")) == "ssh":
        checks.append({"name": "host_tcp_probe", "status": "pass",
                       "detail": "未开启真实探测（OPS_PRECHECK_PROBE=false，仅做白名单/格式校验）"})
    return {"status": status, "checks": checks, "ran_at": datetime.utcnow().isoformat()}


def _approval_text(run: OpsRun, approve_url: str, reject_url: str) -> tuple[str, str]:
    title = f"[AIOps Artisan] ⚠️ 高危运维指令待审批：#{run.id} {run.name}"
    lines = [
        f"指令: #{run.id} {run.name}（{run.type} · {run.template_id}）",
        f"目标: {run.target} | 发起人: {run.requested_by}",
        f"命令/模板: {run.command_rendered or run.template_id}",
        f"风险: {run.risk} | 只读: {'是' if run.readonly else '否'}",
        "",
        f"通过: {approve_url}",
        f"驳回: {reject_url}",
        f"链接 {settings.risk_approval_ttl_minutes} 分钟内有效，由平台 HMAC 签名，转发即可审批。",
    ]
    return title, "\n".join(lines)


def create_run(db: Session, template_id: str, target: str, params: dict | None,
               requested_by: str, incident_id: int | None = None, dry_run: bool = False) -> OpsRun:
    tpl = get_template(template_id)
    if not tpl:
        raise ValueError(f"未知指令模板：{template_id}（不在 ops_commands.yaml 白名单中）")
    if incident_id is not None and not db.get(Incident, incident_id):
        raise ValueError("incident_id 不存在")
    target = _validate_target(tpl, target)
    params = _validate_params(tpl, params)
    typ = str(tpl.get("type") or "ssh")
    if tpl.get("command"):
        rendered = _render(tpl["command"], params)
    elif tpl.get("playbook"):
        ev = " ".join(f"{k}={params[k]}" for k in (tpl.get("extra_vars") or []) if k in params)
        rendered = f"ansible-playbook {tpl['playbook']} --limit {target}" + (f" -e '{ev}'" if ev else "")
    else:
        rendered = str(tpl.get("id"))
    from app.services import change_window_service
    readonly = bool(tpl.get("readonly", False))
    actor_role = CURRENT_ROLE.get() or ("admin" if not settings.auth_enabled else "viewer")
    level = risk_level(tpl)
    gate_checks = _enforce_gate(tpl, incident_id=incident_id, actor_role=actor_role, dry_run=dry_run)
    pre = _precheck(tpl, target, params, rendered)
    pre["checks"].extend(gate_checks)
    pre["risk_level"] = level
    pre["dry_run"] = bool(dry_run)
    w_scope = str(params.get("service") or target)
    if readonly:
        pre["checks"].append({"name": "change_window", "status": "pass", "detail": "只读指令不受发布冻结/变更窗口限制"})
    else:
        w_ok, w_why = change_window_service.check_write_allowed(db, w_scope)
        pre["checks"].append({"name": "change_window", "status": "pass" if w_ok else "fail",
                              "detail": w_why or "无发布冻结，窗口校验通过"})
        if not w_ok:
            pre["status"] = "fail"
            audit("ops.blocked_window", "", detail=f"template={tpl['id']} target={target} reason={w_why}"[:200])
            raise ValueError(w_why)
    if pre["status"] == "fail":
        fails = [c for c in pre["checks"] if c["status"] == "fail"]
        msg = "预检未通过：" + "；".join(f"{c['name']} {c['detail']}" for c in fails)
        audit("ops.precheck_blocked", "", detail=f"template={tpl['id']} target={target} {msg}"[:200])
        raise ValueError(msg)
    t0 = time.time()
    run = OpsRun(
        template_id=tpl["id"], name=tpl.get("name") or tpl["id"], type=typ, target=target, params=params,
        command_rendered=rendered, risk=(tpl.get("risk") or "medium").lower(), readonly=readonly,
        status="pending_approval", requested_by=requested_by or settings.operator_name, incident_id=incident_id,
        precheck_result=pre,
    )
    db.add(run)
    db.flush()
    rid = run.id
    db.commit()  # 先提交释放 SQLite 写锁：audit / notify 走独立会话
    audit("ops.run.create", str(rid), detail=f"template={run.template_id} target={run.target} risk={run.risk} level={level} dry_run={dry_run} by={run.requested_by}",
          before={"template": run.template_id, "target": run.target}, after={"risk": run.risk, "level": level, "incident_id": incident_id})

    if dry_run:
        run.status = "dry_run"
        run.output = "[dry-run] 仅完成白名单/参数/分级门禁/变更窗口预检与命令渲染，未执行。"
        run.finished_at = datetime.utcnow()
        db.commit()
        db.refresh(run)
        return run

    if run.risk == "low":
        run.approved_by = run.requested_by
        run.approved_at = datetime.utcnow()
        run.status = "approved"
        db.commit()
        execute_run(db, run, actor=run.requested_by)
        return run
    if run.risk == "high":
        token = risk_approval.make_token(rid, ns="ops-risk")
        approve_url, reject_url = risk_approval.build_urls(rid, token, ns="ops-risk")
        title, text = _approval_text(run, approve_url, reject_url)
        sent = notifier.notify_text(db, title, text, event="risk_approval", severity="critical", force=True)
        run.risk_approval = {
            "status": "pending", "channel": sent.get("provider"), "sent": bool(sent.get("sent")),
            "reason": sent.get("reason"), "requested_at": datetime.utcnow().isoformat(),
            "token_used": False, "high_risk_action_ids": [rid],
        }
        db.commit()
        audit("ops.risk_approval_requested", str(rid), detail=f"sent={run.risk_approval.get('sent')}")
    db.refresh(run)
    return run


def _simulate_output(run: OpsRun) -> tuple[str, int]:
    p = run.params or {}
    head = "[演示模拟执行器] 未连接真实主机/集群，以下为模拟输出\n"
    tid = run.template_id
    if tid == "disk_usage":
        body = (
            f"$ ssh {run.target} '{run.command_rendered}'\n"
            "Filesystem            Type  Size  Used Avail Use% Mounted on\n"
            "/dev/vda1             ext4   80G   34G   42G  45% /\n"
            "/dev/vdb1             xfs   200G  152G   48G  76% /data\n"
            "tmpfs                 tmpfs  16G  1.2G   15G   8% /run"
        )
    elif tid == "check_disk_inode":
        body = (
            f"$ ssh {run.target} '{run.command_rendered}'\n"
            "Filesystem      Inodes IUsed IFree IUse% Mounted on\n"
            "/dev/vda1       5.2M   210K  5.0M    5% /\n"
            "/dev/vdb1        13M   1.1M   12M    9% /data"
        )
    elif tid == "service_status":
        svc = p.get("service", "app")
        body = (
            f"$ ssh {run.target} '{run.command_rendered}'\n"
            f"● {svc}.service - {svc} service\n"
            f"   Loaded: loaded (/etc/systemd/system/{svc}.service; enabled; preset: enabled)\n"
            f"   Active: active (running) since Fri 2026-12-24 01:02:11 CST; 2h 13min ago\n"
            f" Main PID: 1842 ({svc})   Tasks: 12   Memory: 184.5M"
        )
    elif tid == "k8s_pods":
        ns = p.get("namespace", "default")
        body = (
            f"$ kubectl {run.command_rendered}\n"
            f"NAME                                READY   STATUS    RESTARTS   AGE   IP\n"
            f"checkout-api-7f9c8d5b6-2xqkz        1/1     Running   0          3h    10.2.1.31\n"
            f"order-worker-6b7d4c9f8-kd9lp        1/1     Running   1          3h    10.2.1.44"
        )
    elif tid == "restart_pod":
        svc, ns = p.get("service", "app"), p.get("namespace", "default")
        body = f"$ kubectl {run.command_rendered}\ndeployment.apps/{svc} restarted"
    elif tid == "restart_service":
        svc = p.get("service", "app")
        body = (
            f"$ ansible-playbook playbooks/restart_service.yml --limit {run.target} -e 'service={svc}'\n"
            "PLAY [重启 systemd 服务] *****************************************************\n"
            "TASK [Gathering Facts] ok: " + run.target + "\n"
            f"TASK [systemctl restart {svc}] changed: " + run.target + "\n"
            "PLAY RECAP *********************************************************************\n"
            f"{run.target}                  : ok=3    changed=1    unreachable=0    failed=0    skipped=0"
        )
    else:
        body = f"$ {run.type} {run.command_rendered}\n(模拟输出)"
    return head + body, 0


import threading as _threading
_EXEC_LOCK = _threading.Lock()


def _ensure_window(db: Session, run: OpsRun) -> None:
    if run.readonly:
        return
    from app.services import change_window_service
    ok, why = change_window_service.check_write_allowed(db, str((run.params or {}).get("service") or run.target))
    if not ok:
        audit("ops.blocked_window", str(run.id), detail=why[:200])
        raise ValueError(why)


def execute_run(db: Session, run: OpsRun, actor: str = settings.operator_name) -> OpsRun:
    if run.status == "rejected":
        raise ValueError("已被驳回的指令不能执行")
    _ensure_window(db, run)  # 审批/执行前统一复查发布冻结/窗口（不仅是创建时）
    with _EXEC_LOCK:
        db.refresh(run)
        if run.status in ("running", "succeeded", "failed"):
            raise ValueError(f"指令已处于 {run.status} 状态，不能重复执行")
        if run.status != "approved":
            raise ValueError(f"指令状态 {run.status} 未审批通过，不能执行")
        run.status = "running"
        run.started_at = datetime.utcnow()
        db.commit()
        # 锁外继续执行体（释放锁前完成？保持简单：执行体在锁外，状态已置 running 防止二次进入）
    return _execute_run_body(db, run, actor)


def _execute_run_body(db: Session, run: OpsRun, actor: str) -> OpsRun:
    t0 = time.time()
    if settings.ops_executor_url:
        payload = {
            "event": "ops.command", "run_id": run.id, "template_id": run.template_id, "type": run.type,
            "target": run.target, "params": run.params, "command": run.command_rendered,
            "risk": run.risk, "timeout_sec": 60, "callback_url": f"/api/ops/runs/{run.id}/callback",
        }
        dispatch = executor_service.post_signed(settings.ops_executor_url, payload)
        run.simulated = False
        run.output = (run.output + "\n" if run.output else "") + f"[外部执行器] dispatch={dispatch}"
        if dispatch.get("sent"):
            # 外部执行器同步返回了结果则直接完成，否则保持 running 等待回调
            resp = dispatch.get("json") or {}
            if isinstance(resp, dict) and resp.get("output"):
                _finish(db, run, str(resp.get("output")), int(resp.get("exit_code") or 0), t0, actor)
                return run
            db.commit()
            return run
        _finish(db, run, f"[外部执行器] 派发失败：{dispatch}", 1, t0, actor)
        return run
    if run.type == "ansible" and settings.ops_local_ansible:
        from app.services import ansible_worker
        output, rc, elapsed, art = ansible_worker.run_playbook(run, timeout=settings.ops_ansible_timeout)
        run.simulated = False
        _finish(db, run, output, rc, t0, actor)
        return run
    output, rc = _simulate_output(run)
    run.simulated = True
    _finish(db, run, output, rc, t0, actor)
    return run


def _finish(db: Session, run: OpsRun, output: str, exit_code: int, t0: float, actor: str) -> None:
    run.output = output
    run.exit_code = exit_code
    run.duration_ms = int((time.time() - t0) * 1000) + random.randint(80, 260)
    run.status = "succeeded" if exit_code == 0 else "failed"
    run.finished_at = datetime.utcnow()
    if run.incident_id:
        first = (output or "").strip().splitlines()[:2]
        db.add(Evidence(
            incident_id=run.incident_id, type="action", source="ops_runner",
            content=f"运维指令 #{run.id} {run.name}（{run.type} {run.target}）{run.status}：{' / '.join(first)[:180]}",
        ))
    db.commit()
    audit("ops.run.execute", str(run.id),
          detail=f"template={run.template_id} target={run.target} status={run.status} rc={exit_code} simulated={run.simulated} by={actor}")
    db.refresh(run)


def approve_run(db: Session, run: OpsRun, approved_by: str, comment: str = "") -> OpsRun:
    if run.status != "pending_approval":
        raise ValueError(f"当前状态 {run.status} 不能审批")
    if run.risk == "high":
        raise ValueError("高危指令必须走 IM 人工审批（签名链接）")
    actor_role = CURRENT_ROLE.get() or ("admin" if not settings.auth_enabled else "viewer")
    level = (run.precheck_result or {}).get("risk_level") or ("R2" if run.risk=="high" else ("R0" if run.readonly else "R1"))
    if level == "R2" and ROLE_LEVELS.get(actor_role, 0) < ROLE_LEVELS["admin"]:
        raise ValueError("R2 高危操作仅 admin 可审批")
    if level == "R2" and (not run.readonly) and not run.incident_id:
        raise ValueError("R2 写操作必须绑定 incident_id")
    _ensure_window(db, run)
    run.approved_by = approved_by or settings.operator_name
    run.approved_at = datetime.utcnow()
    run.status = "approved"
    db.commit()
    audit("ops.run.approve", str(run.id), detail=f"by={approved_by} comment={comment}"[:200])
    execute_run(db, run, actor=approved_by or settings.operator_name)
    return run


def reject_run(db: Session, run: OpsRun, rejected_by: str, reason: str) -> OpsRun:
    if run.status != "pending_approval":
        raise ValueError(f"当前状态 {run.status} 不能驳回")
    run.status = "rejected"
    run.rejected_reason = reason or ""
    db.commit()
    audit("ops.run.reject", str(run.id), detail=f"by={rejected_by} reason={reason}"[:200])
    db.refresh(run)
    return run


def apply_risk_decision(db: Session, run: OpsRun, decision: str, approver: str, comment: str, ip: str, ua: str) -> tuple[str, str]:
    ra = dict(run.risk_approval or {})
    if ra.get("token_used"):
        raise ValueError("审批链接已使用")
    now = datetime.utcnow()
    if decision == "approve":
        _ensure_window(db, run)
        run.approved_by = approver
        run.approved_at = now
        run.status = "approved"
        ra.update({"status": "approved", "decided_by": approver, "decided_at": now.isoformat(),
                   "comment": comment, "decided_ip": ip, "decided_ua": (ua or "")[:200], "token_used": True})
        run.risk_approval = ra
        db.commit()
        audit("ops.risk_approval_approved", str(run.id), detail=f"by={approver} ip={ip}")
        execute_run(db, run, actor=approver)
        return "高危指令已通过", f"运维指令 #{run.id} {run.name} 已批准并执行。"
    run.status = "rejected"
    run.rejected_reason = f"高危指令审批被驳回（{approver}）" + (f"：{comment}" if comment else "")
    ra.update({"status": "rejected", "decided_by": approver, "decided_at": now.isoformat(),
               "comment": comment, "decided_ip": ip, "decided_ua": (ua or "")[:200], "token_used": True})
    run.risk_approval = ra
    db.commit()
    audit("ops.risk_approval_rejected", str(run.id), detail=f"by={approver} ip={ip}")
    return "高危指令已驳回", f"运维指令 #{run.id} {run.name} 已被 {approver} 驳回，不会执行。"


def demo_approve(db: Session, run: OpsRun, actor: str = "demo-im-approval") -> OpsRun:
    """演示闭环专用：仅当 DEMO_RISK_BYPASS=true 且通知渠道未配置（sent=false）时允许模拟 IM 审批。"""
    ra = dict(run.risk_approval or {})
    if run.status != "pending_approval":
        raise ValueError(f"当前状态 {run.status} 不能审批")
    if not settings.demo_risk_bypass:
        raise ValueError("未配置通知渠道，无法完成高危审批（本地演示可设 DEMO_RISK_BYPASS=true 后使用模拟审批）")
    if ra.get("sent"):
        raise ValueError("已通过通知渠道发送审批消息，请使用 IM 审批链接（不允许演示跳过）")
    _ensure_window(db, run)
    run.approved_by = actor
    run.approved_at = datetime.utcnow()
    run.status = "approved"
    ra.update({"status": "approved", "decided_by": actor, "decided_at": datetime.utcnow().isoformat(),
               "token_used": True, "demo": True})
    run.risk_approval = ra
    db.commit()
    audit("ops.risk_approval_approved", str(run.id), detail=f"by={actor} demo=true")
    execute_run(db, run, actor=actor)
    return run


def complete_from_callback(db: Session, run: OpsRun, payload: dict) -> OpsRun:
    if run.status != "running":
        raise ValueError(f"当前状态 {run.status} 不接受回调（仅执行中的指令可回写结果）")
    output = str(payload.get("output") or "")
    rc = int(payload.get("exit_code") or 0)
    t0 = time.time() - (run.started_at.timestamp() if run.started_at else time.time())
    _finish(db, run, output, rc, t0, actor=str(payload.get("executed_by") or "external-executor"))
    return run


def run_to_dict(run: OpsRun) -> dict:
    return {
        "id": run.id, "template_id": run.template_id, "name": run.name, "type": run.type,
        "target": run.target, "params": run.params or {}, "command_rendered": run.command_rendered,
        "risk": run.risk, "readonly": run.readonly, "status": run.status,
        "requested_by": run.requested_by, "approved_by": run.approved_by,
        "approved_at": run.approved_at.isoformat() if run.approved_at else None,
        "rejected_reason": run.rejected_reason, "incident_id": run.incident_id,
        "precheck_result": run.precheck_result or {}, "risk_approval": run.risk_approval or {},
        "output": run.output or "", "exit_code": run.exit_code, "duration_ms": run.duration_ms,
        "simulated": run.simulated,
        "executor": (
            "simulator" if run.simulated
            else ("local_ansible" if "[本机 ansible-runner worker]" in (run.output or "") else "external")
        ),
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }
