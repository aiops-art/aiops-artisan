"""故障自愈服务（M2）：计划生成（模板 + LLM 双路径）、动作白名单、审批/驳回、结果回填。

边界（红线）：
- 平台不直接执行任何写操作；L0=建议（人工执行后回填），L1=受控执行（审批后由外部通道执行，M3）
- 动作必须是白名单 key；未知动作与高风险动作强制标记 manual_required（不可自动执行）
"""
import json
import time
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import Asset, Incident, RemediationPlan, RemediationAction
from app.services import asset_service
from app.services.ai_report_service import parse_json_object
from app.services.change_service import find_recent_changes
from app.services.incident_engine import incident_to_dict
from app.services.llm_adapter import chat, is_available as llm_available

# ---------------- 动作白名单 ----------------
ACTION_CATALOG: dict[str, dict] = {
    "restart_pod": {
        "name": "重启异常 Pod / 滚动重启", "risk": "low", "executable": True,
        "precheck": ["确认 Pod 处于 CrashLoop/异常状态", "确认无同批发布在途"],
        "rollback": "再次重启或回滚上一版本",
    },
    "scale_up": {
        "name": "扩容副本 / 升配资源", "risk": "low", "executable": True,
        "precheck": ["确认当前副本/规格受资源上限约束", "确认 HPA 未接管或已同步"],
        "rollback": "缩回原副本数 / 原规格",
    },
    "rollback_deploy": {
        "name": "回滚最近一次发布", "risk": "medium", "executable": True,
        "precheck": ["确认存在最近一次发布变更且已关联本事件", "确认目标版本镜像/配置可用"],
        "rollback": "重新发布当前版本",
    },
    "clear_disk": {
        "name": "清理或扩容磁盘", "risk": "low", "executable": True,
        "precheck": ["确认磁盘使用率超过阈值", "确认清理对象为日志/临时目录"],
        "rollback": "无需回滚（仅清理缓存/日志）",
    },
    "drain_node": {
        "name": "驱逐节点业务 Pod", "risk": "medium", "executable": True,
        "precheck": ["确认节点上 Pod 有副本可迁移", "确认非单副本有状态服务"],
        "rollback": "uncordon 节点并恢复调度",
    },
    "restore_config": {
        "name": "恢复上一版配置", "risk": "medium", "executable": True,
        "precheck": ["确认配置差异与变更记录", "确认回退版本存在"],
        "rollback": "再次切换到当前配置",
    },
    "scale_down": {
        "name": "缩容 / 下线资源", "risk": "high", "executable": False,
        "precheck": ["确认资源确实闲置且无引用"], "rollback": "重新扩容",
    },
    "delete_resource": {
        "name": "删除资源", "risk": "high", "executable": False,
        "precheck": ["确认资源已备份且无引用"], "rollback": "从备份恢复",
    },
    "db_change": {
        "name": "数据库变更", "risk": "high", "executable": False,
        "precheck": ["需 DBA 评估与变更审批"], "rollback": "备份恢复或反向 SQL",
    },
    "failover": {
        "name": "主备切换", "risk": "high", "executable": False,
        "precheck": ["确认主备复制状态与延迟"], "rollback": "切回原主",
    },
    "manual_triage": {
        "name": "人工排查确认（无自动动作建议）", "risk": "low", "executable": False,
        "precheck": ["结合指标/日志/变更人工确认故障点"], "rollback": "不适用",
    },
}

REMEDIATION_SYSTEM = (
    "你是资深 SRE。基于给定的事件/资产数据输出处置计划。只输出 JSON 对象："
    '{"summary":"一句话结论","actions":[{"action_key":"...","target":"...","reason":"...","params":{}}]}。'
    "action_key 只能从以下白名单选择：" + ", ".join(ACTION_CATALOG.keys()) + "。"
    "破坏性动作（scale_down/delete_resource/db_change/failover）只能作为人工建议，不得描述为自动执行；"
    "证据不足时选择 manual_triage。不得臆造指标或资源。"
)


def _catalog_action(action_key: str, target: str, reason: str = "", params: dict | None = None,
                    executable_override: bool | None = None) -> dict:
    meta = ACTION_CATALOG.get(action_key)
    if not meta:
        return {
            "action_key": action_key, "action_name": "未在白名单的动作（需人工确认）",
            "target": target, "risk": "high", "executable": False,
            "params": params or {}, "precheck": ["动作不在白名单，需人工评估"],
            "rollback": "未知", "reason": reason,
        }
    return {
        "action_key": action_key, "action_name": meta["name"], "target": target,
        "risk": meta["risk"],
        "executable": meta["executable"] if executable_override is None else executable_override,
        "params": params or {}, "precheck": list(meta["precheck"]),
        "rollback": meta["rollback"], "reason": reason,
    }


def _dedupe(actions: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for a in actions:
        k = (a["action_key"], a["target"])
        if k in seen:
            continue
        seen.add(k)
        out.append(a)
    return out


def _template_actions_incident(db: Session, incident: Incident) -> list[dict]:
    rc = incident.root_cause or ""
    svc = incident.service or "unknown"
    pod_target = f"{incident.namespace}/{incident.service}"
    acts: list[dict] = []
    if "内存" in rc or "OOM" in rc.upper():
        acts.append(_catalog_action("scale_up", svc, "内存超阈值 / OOM 风险，评估扩容或调大 limit", {"dimension": "memory"}))
        acts.append(_catalog_action("restart_pod", pod_target, "Pod 异常重启 / OOMKilled 后恢复", {"component": "pod"}))
    if "CPU" in rc.upper():
        acts.append(_catalog_action("scale_up", svc, "CPU 饱和/限流，评估扩容或限流", {"dimension": "cpu"}))
    if "磁盘" in rc:
        acts.append(_catalog_action("clear_disk", f"{incident.cluster}/{incident.service}", "磁盘空间异常，清理日志或扩容"))
    if "节点" in rc:
        acts.append(_catalog_action("drain_node", f"{incident.cluster}/node", "节点不可用，驱逐业务 Pod 并修复节点"))
    if "崩溃" in rc or "Pod" in rc:
        acts.append(_catalog_action("restart_pod", pod_target, "Pod 崩溃/重启，重启恢复", {"component": "pod"}))
    if "变更" in rc or find_recent_changes(db, incident.service, incident.cluster):
        acts.append(_catalog_action("rollback_deploy", svc, "故障前存在相关变更，优先回滚验证", {"component": "deployment"}))
    if not acts:
        acts.append(_catalog_action("manual_triage", svc, f"根因待确认（{rc or '未知'}），先人工排查"))
    return _dedupe(acts)


def _template_actions_assets(db: Session, assets: list[Asset]) -> list[dict]:
    acts: list[dict] = []
    for a in assets:
        m = asset_service._latest_metrics(db, a.id)
        if (m.get("cpu") or 0) >= 88:
            acts.append(_catalog_action("scale_up", a.id, f"CPU {m['cpu']}% 超阈值", {"dimension": "cpu"}))
        if (m.get("mem") or 0) >= 88:
            acts.append(_catalog_action("scale_up", a.id, f"内存 {m['mem']}% 超阈值", {"dimension": "memory"}))
        if (m.get("disk") or 0) >= 90 or (m.get("usage") or 0) >= 90:
            acts.append(_catalog_action("clear_disk", a.id, "存储使用率超阈值，清理或扩容"))
        if a.status != "Running":
            acts.append(_catalog_action("scale_down", a.id, f"资产状态 {a.status}，确认后可下线（高风险，仅建议）"))
    if not acts:
        acts.append(_catalog_action("manual_triage", assets[0].id if assets else "assets", "资产指标未超阈值，无需处置"))
    return _dedupe(acts)


def _llm_actions(db: Session, incident: Incident | None, assets: list[Asset], issue: str) -> tuple[list[dict] | None, str]:
    if not llm_available():
        return None, "LLM disabled"
    ctx: dict = {"issue": issue}
    if incident:
        d = incident_to_dict(incident)
        ctx["incident"] = {k: d.get(k) for k in (
            "id", "title", "service", "cluster", "namespace", "severity", "status",
            "root_cause", "confidence", "summary", "alert_count")}
        ctx["evidences"] = [e.get("content") for e in (d.get("evidences") or [])][:10]
        ctx["recent_changes"] = [c.summary for c in find_recent_changes(db, incident.service, incident.cluster)]
    if assets:
        ctx["assets"] = [{"id": a.id, "service": a.service, "region": a.region, "status": a.status} for a in assets[:20]]
    res = chat(REMEDIATION_SYSTEM, "生成处置计划。数据：" + json.dumps(ctx, ensure_ascii=False, default=str)[:10000])
    if not res.get("ok") or not res.get("text"):
        return None, str(res.get("reason", "LLM call failed"))
    obj = parse_json_object(res.get("text"))
    if not obj or not isinstance(obj.get("actions"), list) or not obj["actions"]:
        return None, "LLM output not valid plan JSON"
    acts = []
    for item in obj["actions"][:10]:
        if not isinstance(item, dict):
            continue
        key = str(item.get("action_key") or "manual_triage").strip()
        target = str(item.get("target") or "").strip()
        if not target:
            target = incident.service if incident else (assets[0].id if assets else "unknown")
        acts.append(_catalog_action(key, target, str(item.get("reason") or ""), item.get("params") or {}))
    if not acts:
        return None, "LLM returned empty actions"
    return _dedupe(acts), "ok"


def generate_plan(db: Session, incident_id: int | None = None, asset_ids: list[str] | None = None,
                  issue: str | None = None, prompt: str | None = None, created_by: str = settings.operator_name) -> RemediationPlan:
    t0 = time.time()
    incident = None
    asset_list: list[Asset] = []
    if incident_id:
        incident = db.get(Incident, incident_id)
        if not incident:
            raise ValueError("Incident not found")
    if asset_ids:
        asset_list = db.query(Asset).filter(Asset.id.in_(asset_ids)).all()
    if not incident and not asset_list:
        raise ValueError("incident_id or asset_ids is required")

    if incident:
        title = f"自愈计划：{incident.title}"
        issue_text = issue or incident.summary or incident.root_cause or ""
    else:
        title = f"自愈计划：资产处置（{len(asset_list)} 项）"
        issue_text = issue or f"资产处置：{', '.join(a.id for a in asset_list[:3])}"

    used_llm = False
    llm_reason = "LLM disabled"
    acts: list[dict] | None = None
    if prompt or llm_available():
        acts, llm_reason = _llm_actions(db, incident, asset_list, issue_text)
        used_llm = acts is not None
    if acts is None:
        acts = _template_actions_incident(db, incident) if incident else _template_actions_assets(db, asset_list)

    mode = "executable" if settings.remediation_mode == "executable" else "advice"
    plan = RemediationPlan(
        incident_id=incident.id if incident else None,
        asset_id=asset_list[0].id if asset_list else None,
        title=title,
        issue=issue_text,
        mode=mode,
        status="pending_approval" if mode == "executable" else "draft",
        created_by=created_by,
        fallback=not used_llm,
    )
    db.add(plan)
    db.flush()

    exec_cnt = manual_cnt = 0
    for i, a in enumerate(acts):
        is_exec = bool(a["executable"]) and mode == "executable"
        # L0 模式下所有动作都只是建议，标 pending（人工执行后回填）
        if a["risk"] == "high" or not a["executable"]:
            status = "manual_required"
            manual_cnt += 1
        elif mode == "executable":
            status = "pending"
            exec_cnt += 1
        else:
            status = "pending"
            exec_cnt += 1
        db.add(RemediationAction(
            plan_id=plan.id, seq=i + 1, action_key=a["action_key"], action_name=a["action_name"],
            target=a["target"], risk=a["risk"], executable=a["executable"], params=a.get("params") or {},
            precheck=a.get("precheck") or [], rollback=a.get("rollback") or "", reason=a.get("reason") or "",
            status=status,
        ))
    max_risk = "high" if any(a["risk"] == "high" for a in acts) else ("medium" if any(a["risk"] == "medium" for a in acts) else "low")
    plan.summary = (
        f"共 {len(acts)} 个动作（可执行 {exec_cnt} / 需人工 {manual_cnt}），最高风险 {max_risk}。"
        + ("L0 建议模式：人工执行后请回填结果。" if mode == "advice" else "L1 受控执行：需审批通过后方可由外部通道执行。")
    )
    plan.result = {"max_risk": max_risk, "action_count": len(acts), "llm": used_llm, "llm_reason": llm_reason,
                   "duration_ms": int((time.time() - t0) * 1000)}
    db.commit()
    db.refresh(plan)
    return plan


def approve_plan(db: Session, plan: RemediationPlan, approved_by: str = settings.operator_name) -> RemediationPlan:
    if plan.status != "pending_approval":
        raise ValueError(f"只有 pending_approval 状态的计划可以审批（当前 {plan.status}）")
    plan.status = "approved"
    plan.approved_by = approved_by or settings.operator_name
    plan.approved_at = datetime.utcnow()
    for a in db.query(RemediationAction).filter(RemediationAction.plan_id == plan.id).all():
        if a.status == "pending":
            a.status = "approved"
    db.commit()
    db.refresh(plan)
    return plan


def reject_plan(db: Session, plan: RemediationPlan, rejected_by: str = settings.operator_name, reason: str = "") -> RemediationPlan:
    if plan.status != "pending_approval":
        raise ValueError(f"只有 pending_approval 状态的计划可以驳回（当前 {plan.status}）")
    plan.status = "rejected"
    plan.rejected_by = rejected_by or settings.operator_name
    plan.rejected_reason = reason or ""
    for a in db.query(RemediationAction).filter(RemediationAction.plan_id == plan.id).all():
        if a.status in ("pending", "approved"):
            a.status = "skipped"
    db.commit()
    db.refresh(plan)
    return plan


def record_result(db: Session, plan: RemediationPlan, items: list[dict], executed_by: str = settings.operator_name) -> RemediationPlan:
    """回填执行结果（L0 人工执行 / M3 外部通道回调复用）。"""
    if plan.status not in ("draft", "approved", "executing"):
        raise ValueError(f"当前状态 {plan.status} 不接受结果回填")
    if not items:
        raise ValueError("items 不能为空")
    actions = {a.id: a for a in db.query(RemediationAction).filter(RemediationAction.plan_id == plan.id).all()}
    now = datetime.utcnow()
    for it in items:
        aid = it.get("action_id")
        st = (it.get("status") or "").lower()
        if aid not in actions:
            raise ValueError(f"action {aid} 不属于该计划")
        if st not in ("done", "failed", "skipped"):
            raise ValueError("status must be done / failed / skipped")
        a = actions[aid]
        a.status = st
        a.output = it.get("output") or ""
        if a.started_at is None:
            a.started_at = now
        a.finished_at = now
    db.flush()

    rows = db.query(RemediationAction).filter(RemediationAction.plan_id == plan.id).all()
    if any(a.status == "failed" for a in rows):
        plan.status = "failed"
    elif all(a.status in ("done", "skipped", "manual_required") for a in rows):
        plan.status = "succeeded"
    else:
        plan.status = "executing" if plan.status == "approved" else plan.status
    plan.executed_at = now
    plan.result = {
        **(plan.result or {}),
        "recorded_by": executed_by or settings.operator_name,
        "items": [{"action_id": a.id, "action_key": a.action_key, "status": a.status, "output": a.output} for a in rows],
    }
    db.commit()
    db.refresh(plan)
    return plan


def plan_to_dict(plan: RemediationPlan, actions: list[RemediationAction] | None = None) -> dict:
    d = {c.name: getattr(plan, c.name) for c in plan.__table__.columns}
    for k in ("approved_at", "executed_at", "created_at"):
        if d.get(k) is not None:
            d[k] = d[k].isoformat()
    d["actions"] = [{
        "id": a.id, "seq": a.seq, "action_key": a.action_key, "action_name": a.action_name,
        "target": a.target, "risk": a.risk, "executable": a.executable, "params": a.params or {},
        "precheck": a.precheck or [], "rollback": a.rollback, "reason": a.reason,
        "status": a.status, "output": a.output,
        "started_at": a.started_at.isoformat() if a.started_at else None,
        "finished_at": a.finished_at.isoformat() if a.finished_at else None,
    } for a in (actions or [])]
    return d
