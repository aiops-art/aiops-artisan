"""自愈预检：对计划动作执行真实预检（HTTP 探活 / 资产指标 / 变更复核），失败阻断投递。"""
from datetime import datetime

import httpx
from sqlalchemy.orm import Session

from app.models.models import Asset, CmsMetric, RemediationAction, RemediationPlan
from app.services.change_service import find_recent_changes


def probe_http(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    """HTTP 探活预检（测试可 monkeypatch 本函数）。"""
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            r = client.get(url)
        ok = 200 <= r.status_code < 400
        return ok, f"GET {url} -> {r.status_code}"
    except Exception as e:
        return False, f"GET {url} 失败: {type(e).__name__}: {e}"


def _asset_metric_check(db: Session, asset_id: str) -> tuple[str, str]:
    asset = db.get(Asset, asset_id)
    if not asset:
        return "warn", f"未找到资产 {asset_id}（指标预检跳过）"
    m = db.query(CmsMetric).filter(CmsMetric.asset_id == asset_id).order_by(CmsMetric.created_at.desc()).first()
    if not m:
        return "warn", f"资产 {asset_id} 暂无指标快照"
    parts = [f"{k}={getattr(m, k)}" for k in ("cpu", "mem", "disk") if getattr(m, k, None) is not None]
    return "pass", f"资产 {asset_id} 最新指标：" + (" ".join(parts) or "-")


def checks_for_action(db: Session, plan: RemediationPlan, action: RemediationAction) -> list[dict]:
    """为一个动作生成并执行预检项。"""
    checks: list[dict] = []
    params = action.params or {}

    urls = params.get("precheck_urls") or []
    if params.get("precheck_url"):
        urls = [params["precheck_url"]] + list(urls)
    for u in urls:
        ok, detail = probe_http(str(u))
        checks.append({"name": "http_probe", "status": "pass" if ok else "fail", "detail": detail})

    key = (action.action_key or "").lower()
    target = action.target or ""
    if key in ("scale_up", "clear_disk", "start_service"):
        status, detail = _asset_metric_check(db, target)
        checks.append({"name": "asset_metric", "status": status, "detail": detail})
    elif key == "rollback_deploy":
        from app.models.models import Incident
        inc = db.get(Incident, plan.incident_id) if plan.incident_id else None
        matches = find_recent_changes(db, getattr(inc, "service", None), getattr(inc, "cluster", None), limit=1) if inc else []
        if matches:
            ch0 = matches[0]
            checks.append({"name": "recent_change", "status": "pass",
                           "detail": f"故障窗口内存在变更 #{ch0.id} {ch0.source} {ch0.version or ''}".strip()})
        else:
            checks.append({"name": "recent_change", "status": "warn", "detail": "窗口内未找到关联变更，回滚目标需人工确认"})
    elif key == "drain_node":
        payload_ok = bool(params.get("node_ready"))
        checks.append({"name": "node_state", "status": "pass" if payload_ok else "warn",
                       "detail": "节点状态已确认" if payload_ok else "未提供节点状态探测地址/结果，需人工确认后执行"})
    elif key == "manual_triage":
        checks.append({"name": "manual_only", "status": "pass", "detail": "人工排查类动作，无需自动预检"})
    elif not checks:
        checks.append({"name": "default", "status": "pass", "detail": "无可执行预检项（未配置 precheck_urls），默认放行"})
    return checks


def run_for_actions(db: Session, plan: RemediationPlan, actions: list[RemediationAction]) -> dict:
    """执行计划动作预检，把逐动作结果写入 plan.result["precheck"] 并返回。"""
    out: dict = {}
    now = datetime.utcnow().isoformat()
    for a in actions:
        checks = checks_for_action(db, plan, a)
        statuses = [c["status"] for c in checks]
        agg = "fail" if "fail" in statuses else ("warn" if "warn" in statuses else "pass")
        out[str(a.id)] = {"status": agg, "checks": checks, "ran_at": now}
    result = dict(plan.result or {})
    result["precheck"] = {**(result.get("precheck") or {}), **out}
    plan.result = result
    db.commit()
    return out


def split_by_precheck(results: dict, actions: list[RemediationAction]) -> tuple[list[RemediationAction], list[RemediationAction]]:
    """按预检结果拆分：通过的 / 被拦截（fail）的；warn 视为放行但保留记录。"""
    passed, blocked = [], []
    for a in actions:
        r = results.get(str(a.id)) or {}
        if r.get("status") == "fail":
            blocked.append(a)
        else:
            passed.append(a)
    return passed, blocked
