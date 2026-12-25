"""资产纳管 / 巡检 / 资产告警服务（云资产管理模块）。

设计要点：
- 资产扫描（mock 与 ee 对齐，3 region × 24 服务 = 87 资产）→ 写 assets/cms_metrics/scan_jobs
- 指标超阈值 → 写 asset_alerts，并桥接进 Incident 引擎（Alertmanager 同构 payload），
  复用 RCA 规则、Runbook 匹配、恢复自动收敛、通知渠道
- 指标恢复正常 → 自动 resolved 对应资产告警并收敛 Incident
"""
import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.core.asset_constants import (
    CMS_DIMENSION_KEYS, CMS_NAMESPACES, GROUP_LABELS, METRIC_THRESHOLDS,
    MOCK_COUNTS, MOCK_SERVICES, SERVICE_GROUPS, SPECS,
)
from app.core.config import settings
from app.models.models import Asset, AssetAlert, CmsMetric, Incident, ScanJob
from app.schemas.schemas import AlertmanagerWebhook
from app.services.incident_engine import ingest_alertmanager

_scan_state = {"scanning": False, "last_scan_time": None}
_METRIC_UNIT = {"cpu": "%", "mem": "%", "disk": "%", "usage": "%", "conn": "%",
                "bandwidth": "%", "packets": "kpps", "requests": "qps", "latency": "ms",
                "drop_rate": "%"}


def _rng(key: str) -> random.Random:
    return random.Random(int(hashlib.md5(key.encode("utf-8")).hexdigest()[:12], 16))


def regions() -> list[str]:
    return [r.strip() for r in (settings.asset_regions or "").split(",") if r.strip()] or ["cn-hongkong"]


# ---------------- 资产扫描（mock，与内置生成规则） ----------------

def _mock_assets() -> list[dict]:
    items: list[dict] = []
    for svc in MOCK_SERVICES:
        count = MOCK_COUNTS.get(svc, 1)
        for region in regions():
            for i in range(count):
                r = _rng(f"{svc}-{region}-{i}")
                suffix = f"{region.split('-')[-1][:3]}{i:02d}"
                aid = f"mock-{svc.lower()}-{suffix}"
                spec_list = SPECS.get(svc) or ["default"]
                items.append({
                    "id": aid,
                    "name": aid,
                    "service": svc,
                    "region": region,
                    "status": r.choice(["Running", "Running", "Running", "Running", "Stopped"]),
                    "spec": r.choice(spec_list),
                    "meta": {},
                    "group_name": SERVICE_GROUPS.get(svc, "infra-edge"),
                    "cms_namespace": CMS_NAMESPACES.get(svc),
                    "cms_dimension_key": CMS_DIMENSION_KEYS.get(svc),
                    "discovered_by_source": "mock-scanner",
                })
    return items


def _mock_metrics(asset: Asset) -> dict[str, float]:
    r = _rng(asset.id)
    svc = (asset.service or "").upper()
    group = asset.group_name or ""
    if svc in {"EIP", "NAT", "VPN", "WIREGUARD-SHI", "SLB", "ALB", "VPC"} or group == "network":
        return {
            "bandwidth": round(r.uniform(10, 97), 1),
            "packets": round(r.uniform(5, 90), 1),
            "conn": round(r.uniform(5, 75), 1),
        }
    if svc in {"OSS", "SLS", "CR", "NAS"}:
        return {
            "usage": round(r.uniform(15, 96), 1),
            "requests": round(r.uniform(5, 85), 1),
            "latency": round(r.uniform(1, 60), 1),
        }
    return {
        "cpu": round(r.uniform(8, 97), 1),
        "mem": round(r.uniform(22, 95), 1),
        "disk": round(r.uniform(12, 94), 1),
        "conn": round(r.uniform(5, 80), 1),
    }


def ingest_asset_alert(db: Session, asset: Asset, alert: AssetAlert, metric: str, value: float, threshold: float,
                       severity: str, alertname: str) -> int | None:
    """把资产告警桥接成 Alertmanager 同构事件，走 Incident 引擎（RCA/Runbook/通知/收敛）。"""
    payload = AlertmanagerWebhook.model_validate({
        "receiver": "eagle-eye-asset",
        "status": "firing",
        "alerts": [{
            "status": "firing",
            "labels": {
                "alertname": alertname,
                "severity": severity,
                "service": asset.service,
                "namespace": asset.group_name or "default",
                "cluster": f"aliyun-{asset.region}",
                "instance": asset.id,
                "asset_name": asset.name or asset.id,
                "source": "eagle-eye-asset",
            },
            "annotations": {
                "summary": f"{asset.name} {metric} = {value} (阈值 {threshold})",
                "description": f"{asset.service} 资产 {asset.id} 指标 {metric} 超过阈值 {threshold}，当前 {value}",
            },
            "startsAt": datetime.utcnow().isoformat() + "Z",
            "fingerprint": f"ee-{asset.id}-{metric}",
        }],
    })
    res = ingest_alertmanager(db, payload)
    ids = res.get("incident_ids") or []
    return ids[0] if ids else None


def resolve_asset_alert(db: Session, asset: Asset, metric: str, alertname: str, value: float) -> bool:
    """指标恢复：关闭资产告警并发 resolved 事件让 Incident 自动收敛。"""
    open_alerts = db.query(AssetAlert).filter(
        AssetAlert.asset_id == asset.id,
        AssetAlert.metric == metric,
        AssetAlert.resolved_at.is_(None),
    ).all()
    if not open_alerts:
        return False
    now = datetime.utcnow()
    for a in open_alerts:
        a.resolved_at = now
    db.flush()
    payload = AlertmanagerWebhook.model_validate({
        "receiver": "eagle-eye-asset",
        "status": "resolved",
        "alerts": [{
            "status": "resolved",
            "labels": {
                "alertname": alertname,
                "severity": "warning",
                "service": asset.service,
                "namespace": asset.group_name or "default",
                "cluster": f"aliyun-{asset.region}",
                "instance": asset.id,
                "source": "eagle-eye-asset",
            },
            "annotations": {"summary": f"{asset.id} {metric} 恢复正常（{value}）"},
            "startsAt": now.isoformat() + "Z",
            "endsAt": now.isoformat() + "Z",
            "fingerprint": f"ee-{asset.id}-{metric}",
        }],
    })
    ingest_alertmanager(db, payload)
    return True


def run_scan(db: Session) -> dict:
    if _scan_state["scanning"]:
        return {"status": "already_running"}
    _scan_state["scanning"] = True
    job = ScanJob(status="running", scanner_count=len(MOCK_SERVICES), region_count=len(regions()))
    db.add(job)
    db.commit()
    db.refresh(job)

    discovered = updated = alerts_created = alerts_resolved = 0
    try:
        scanned = _mock_assets()
        for item in scanned:
            existing = db.get(Asset, item["id"])
            if existing:
                existing.name = item["name"]
                existing.status = item["status"]
                existing.spec = item["spec"]
                existing.group_name = item["group_name"]
                existing.cms_namespace = item["cms_namespace"]
                existing.cms_dimension_key = item["cms_dimension_key"]
                existing.updated_at = datetime.utcnow()
                asset = existing
                updated += 1
            else:
                asset = Asset(
                    id=item["id"], name=item["name"], service=item["service"], region=item["region"],
                    status=item["status"], spec=item["spec"], meta=item["meta"],
                    cms_namespace=item["cms_namespace"], cms_dimension_key=item["cms_dimension_key"],
                    group_name=item["group_name"], discovered_by_source=item["discovered_by_source"],
                )
                db.add(asset)
                discovered += 1
            db.flush()

            # 写入指标快照（追加式，保留最近 60 条/资产，供历史趋势查询）
            metrics = _mock_metrics(asset)
            for name, value in metrics.items():
                db.add(CmsMetric(
                    asset_id=asset.id, namespace=asset.cms_namespace or "",
                    metric_name=name, value=value, unit=_METRIC_UNIT.get(name, ""),
                ))
            db.flush()
            stale_ids = [r[0] for r in db.query(CmsMetric.id).filter(CmsMetric.asset_id == asset.id)
                         .order_by(CmsMetric.id.desc()).offset(60).all()]
            if stale_ids:
                db.query(CmsMetric).filter(CmsMetric.id.in_(stale_ids)).delete(synchronize_session=False)

            # 阈值判定 → 资产告警 + 桥接 Incident
            for metric, value in metrics.items():
                th = METRIC_THRESHOLDS.get(metric)
                if not th:
                    continue
                threshold, severity, alertname = th
                if value >= threshold:
                    exists = db.query(AssetAlert).filter(
                        AssetAlert.asset_id == asset.id, AssetAlert.metric == metric,
                        AssetAlert.resolved_at.is_(None),
                    ).first()
                    if exists:
                        exists.value = value
                        continue
                    aa = AssetAlert(
                        asset_id=asset.id, asset_name=asset.name, asset_service=asset.service,
                        severity=severity, metric=metric, value=value, threshold=threshold,
                        message=f"{asset.name} {metric} {value} ≥ {threshold}",
                        cms_alert_id=f"mock-alert-{asset.id}-{metric}",
                    )
                    db.add(aa)
                    db.flush()
                    incident_id = ingest_asset_alert(db, asset, aa, metric, value, threshold, severity, alertname)
                    aa.incident_id = incident_id
                    alerts_created += 1
                else:
                    if resolve_asset_alert(db, asset, metric, alertname, value):
                        alerts_resolved += 1
            db.flush()

        # 清理不再纳管的旧资产（region/服务清单调整后的残留 mock 资产）
        scanned_ids = {item["id"] for item in scanned}
        stale = db.query(Asset).filter(~Asset.id.in_(scanned_ids)).all()
        for a in stale:
            db.query(CmsMetric).filter(CmsMetric.asset_id == a.id).delete()
            db.query(AssetAlert).filter(AssetAlert.asset_id == a.id).delete()
            db.delete(a)
        db.flush()

        job.status = "done"
        job.finished_at = datetime.utcnow()
        job.result = {
            "discovered": discovered, "updated": updated,
            "alerts_created": alerts_created, "alerts_resolved": alerts_resolved,
        }
        _scan_state["last_scan_time"] = int(datetime.utcnow().timestamp() * 1000)
        db.commit()
        return {"status": "done", "job_id": job.id, "total": len(scanned),
                "discovered": discovered, "updated": updated,
                "alerts_created": alerts_created, "alerts_resolved": alerts_resolved}
    finally:
        _scan_state["scanning"] = False


def ensure_seeded(db: Session) -> dict | None:
    if db.query(Asset).count() > 0:
        return None
    return run_scan(db)


# ---------------- 查询 ----------------

def _latest_metrics(db: Session, asset_id: str) -> dict[str, float]:
    rows = db.query(CmsMetric).filter(CmsMetric.asset_id == asset_id).order_by(CmsMetric.id.desc()).limit(10).all()
    out: dict[str, float] = {}
    for m in rows:
        if m.metric_name not in out:
            out[m.metric_name] = m.value
    return out


def asset_to_dict(db: Session, a: Asset, with_metrics: bool = True) -> dict:
    d = {
        "id": a.id, "name": a.name, "service": a.service, "region": a.region, "status": a.status,
        "spec": a.spec, "meta": a.meta or {}, "cms_namespace": a.cms_namespace,
        "cms_dimension_key": a.cms_dimension_key, "group_name": a.group_name,
        "group_label": GROUP_LABELS.get(a.group_name, a.group_name),
        "discovered_at": a.discovered_at, "updated_at": a.updated_at,
        "discovered_by_source": a.discovered_by_source, "confidence": a.confidence,
        "is_manual": a.is_manual,
    }
    if with_metrics:
        d["metrics"] = _latest_metrics(db, a.id)
    return d


def list_assets(db: Session, group: str | None = None, service: str | None = None,
                region: str | None = None, status: str | None = None, q: str | None = None) -> list[dict]:
    query = db.query(Asset)
    if group:
        query = query.filter(Asset.group_name == group)
    if service:
        query = query.filter(Asset.service == service)
    if region:
        query = query.filter(Asset.region == region)
    if status:
        query = query.filter(Asset.status == status)
    if q:
        like = f"%{q}%"
        query = query.filter(Asset.name.ilike(like) | Asset.id.ilike(like) | Asset.service.ilike(like))
    rows = query.order_by(Asset.service, Asset.name).limit(500).all()
    return [asset_to_dict(db, a) for a in rows]


def get_asset(db: Session, asset_id: str) -> dict | None:
    a = db.get(Asset, asset_id)
    if not a:
        return None
    d = asset_to_dict(db, a)
    alerts = db.query(AssetAlert).filter(AssetAlert.asset_id == asset_id).order_by(AssetAlert.triggered_at.desc()).limit(20).all()
    d["alerts"] = [{
        "id": x.id, "severity": x.severity, "metric": x.metric, "value": x.value,
        "threshold": x.threshold, "message": x.message, "triggered_at": x.triggered_at,
        "resolved_at": x.resolved_at, "incident_id": x.incident_id,
    } for x in alerts]
    return d


def assets_summary(db: Session) -> dict:
    rows = db.query(Asset).all()
    by_service: dict[str, int] = {}
    by_group: dict[str, int] = {}
    by_region: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for a in rows:
        by_service[a.service] = by_service.get(a.service, 0) + 1
        by_group[a.group_name] = by_group.get(a.group_name, 0) + 1
        by_region[a.region] = by_region.get(a.region, 0) + 1
        by_status[a.status] = by_status.get(a.status, 0) + 1
    return {"total": len(rows), "byService": by_service, "byGroup": by_group,
            "byRegion": by_region, "byStatus": by_status}


def alert_summary(db: Session) -> dict:
    total_assets = db.query(Asset).count()
    critical = db.query(AssetAlert).filter(AssetAlert.severity == "critical", AssetAlert.resolved_at.is_(None)).count()
    warning = db.query(AssetAlert).filter(AssetAlert.severity == "warning", AssetAlert.resolved_at.is_(None)).count()
    return {"critical": critical, "warning": warning, "ok": max(0, total_assets - critical - warning)}


def list_asset_alerts(db: Session, severity: str | None = None, active_only: bool = True, limit: int = 200) -> list[dict]:
    q = db.query(AssetAlert)
    if severity:
        q = q.filter(AssetAlert.severity == severity)
    if active_only:
        q = q.filter(AssetAlert.resolved_at.is_(None))
    rows = q.order_by(AssetAlert.triggered_at.desc()).limit(limit).all()
    return [{
        "id": x.id, "asset_id": x.asset_id, "asset_name": x.asset_name, "asset_service": x.asset_service,
        "severity": x.severity, "metric": x.metric, "value": x.value, "threshold": x.threshold,
        "message": x.message, "incident_id": x.incident_id,
        "triggered_at": x.triggered_at, "resolved_at": x.resolved_at,
    } for x in rows]


def scan_status(db: Session) -> dict:
    job = db.query(ScanJob).order_by(ScanJob.id.desc()).first()
    return {
        "scanning": _scan_state["scanning"],
        "lastScanTime": int(job.started_at.timestamp() * 1000) if job and job.started_at else _scan_state["last_scan_time"],
        "lastJobStatus": job.status if job else None,
        "scannerCount": len(MOCK_SERVICES),
        "regionCount": len(regions()),
        "regions": regions(),
    }


def dashboard(db: Session) -> dict:
    assets = db.query(Asset).order_by(Asset.group_name, Asset.service, Asset.name).all()
    resp = {a.id: asset_to_dict(db, a) for a in assets}
    groups = []
    for key, label in GROUP_LABELS.items():
        items = [resp[a.id] for a in assets if a.group_name == key]
        groups.append({"key": key, "label": label, "count": len(items), "assets": items})
    by_service: dict[str, int] = {}
    for a in assets:
        by_service[a.service] = by_service.get(a.service, 0) + 1
    return {
        "groups": groups,
        "stats": {"total": len(assets), "byService": by_service},
        "scan": scan_status(db),
        "alertSummary": alert_summary(db),
    }


def graph(db: Session, limit: int = 120) -> dict:
    assets = db.query(Asset).order_by(Asset.group_name, Asset.service, Asset.name).limit(limit).all()
    nodes = [{"id": a.id, "label": a.name, "service": a.service, "group": a.group_name, "status": a.status}
             for a in assets]
    by_group: dict[str, list[Asset]] = {}
    for a in assets:
        by_group.setdefault(a.group_name, []).append(a)
    edges = []
    order = ["network", "app-tier", "k8s-cluster", "data-tier", "infra-edge"]
    for i in range(len(order) - 1):
        up = by_group.get(order[i], [])
        down = by_group.get(order[i + 1], [])
        for u in up[:3]:
            for d in down[:2]:
                edges.append({"source": u.id, "target": d.id, "relation": "routes_to"})
    return {"nodes": nodes, "edges": edges}


# ---------------- 运维 AI ----------------

def ai_asset_report(db: Session, asset_ids: list[str] | None = None,
                    prompt: str | None = None) -> dict:
    from app.services.llm_adapter import chat

    query = db.query(Asset)
    if asset_ids:
        query = query.filter(Asset.id.in_(asset_ids))
    assets = query.limit(60).all()
    if not assets:
        return {"report": "未找到指定资产，无法生成报告。", "asset_count": 0, "fallback": True}

    lines = []
    risk = []
    for a in assets:
        m = _latest_metrics(db, a.id)
        lines.append(f"- {a.name} ({a.service}, {a.region}, {a.status}): " + ", ".join(f"{k}={v}" for k, v in m.items()))
        if a.status != "Running":
            risk.append(f"{a.name} 状态为 {a.status}")
        for k, v in m.items():
            th = METRIC_THRESHOLDS.get(k)
            if th and v >= th[0]:
                risk.append(f"{a.name} {k}={v} 超过阈值 {th[0]}")

    summary = "\n".join(lines)
    sys_prompt = "你是资深云基础设施运维专家。基于资产与指标输出精炼的中文运维健康报告（Markdown），含风险项和可执行建议。"
    user_prompt = (prompt or "生成云资产健康巡检报告：概览、风险清单、优化建议。") + f"\n\n资产与指标：\n{summary}"
    res = chat(sys_prompt, user_prompt)
    if res.get("ok") and res.get("text"):
        return {"report": res["text"], "asset_count": len(assets), "fallback": False}

    # 模板报告（LLM 未启用 / 调用失败时）
    alert_s = alert_summary(db)
    report = [
        "## 云资产健康巡检报告",
        "",
        f"- 生成时间：{datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC')}",
        f"- 分析资产数：{len(assets)}",
        f"- 告警概况：critical={alert_s['critical']}，warning={alert_s['warning']}，正常={alert_s['ok']}",
        "",
        "### 风险清单",
    ]
    report += [f"- {r}" for r in risk[:20]] or ["- 未发现超阈值指标或非 Running 资产"]
    report += [
        "",
        "### 优化建议",
        "1. 对 CPU/内存持续超阈值实例评估扩容或限流，并结合最近变更加以核对",
        "2. 非 Running 资产确认是否可下线，避免僵尸资源计入容量",
        "3. 数据层实例确认自动备份与慢查询监控开启",
        "4. 保持定期资产扫描，确保 CMDB 与实际一致",
        "",
        f"*{'LLM 不可用，使用本地模板生成：' + str(res.get('reason', '')) if not res.get('ok') else ''}*",
    ]
    return {"report": "\n".join(report), "asset_count": len(assets), "fallback": True}


def self_heal_plan(db: Session, asset_ids: list[str] | None = None, issue: str | None = None,
                   dry_run: bool = True) -> dict:
    """生成自愈/处置计划（仅生成计划，不执行任何写操作）。"""
    query = db.query(Asset)
    if asset_ids:
        query = query.filter(Asset.id.in_(asset_ids))
    assets = query.limit(30).all()
    actions = []
    for a in assets:
        m = _latest_metrics(db, a.id)
        if m.get("cpu", 0) >= METRIC_THRESHOLDS["cpu"][0]:
            actions.append({"action": "扩容或限流", "target": a.id, "risk": "medium",
                            "status": "planned" if dry_run else "manual_required",
                            "reason": f"CPU {m.get('cpu')}% 超阈值"})
        if m.get("mem", 0) >= METRIC_THRESHOLDS["mem"][0]:
            actions.append({"action": "评估内存扩容 / 排查泄漏", "target": a.id, "risk": "medium",
                            "status": "planned" if dry_run else "manual_required",
                            "reason": f"MEM {m.get('mem')}% 超阈值"})
        if m.get("disk", 0) >= METRIC_THRESHOLDS["disk"][0] or m.get("usage", 0) >= METRIC_THRESHOLDS["usage"][0]:
            actions.append({"action": "清理或扩容存储", "target": a.id, "risk": "low",
                            "status": "planned" if dry_run else "manual_required",
                            "reason": "存储使用率超阈值"})
        if a.status != "Running":
            actions.append({"action": "确认僵尸资源并下线", "target": a.id, "risk": "low",
                            "status": "planned" if dry_run else "manual_required",
                            "reason": f"状态 {a.status}"})
    plan = (
        f"## 自愈 / 处置计划（{'dry-run 只出计划' if dry_run else '需人工执行'}）\n\n"
        f"- 涉及资产：{len(assets)}\n- 处置动作：{len(actions)}\n"
        "- 准入约束：本平台不直接执行写操作，所有动作需走人工或外部执行通道\n"
    )
    if issue:
        plan += f"- 关联问题：{issue}\n"
    return {"plan": plan, "actions": actions, "asset_count": len(assets), "executed": 0}


# ---------------- 历史趋势（运维趋势 + 指标趋势） ----------------

def seed_metric_history(db: Session, days: int = 7) -> dict:
    """为所有资产生成过去 N 天的模拟指标历史（synthetic=True，仅供演示趋势图）。"""
    days = max(1, min(days, 30))
    assets = db.query(Asset).all()
    if not assets:
        return {"inserted": 0, "assets": 0, "days": days, "reason": "no assets"}
    # 清理旧 synthetic 历史，避免重复叠加
    db.query(CmsMetric).filter(CmsMetric.synthetic == True).delete(synchronize_session=False)  # noqa: E712
    inserted = 0
    now = datetime.utcnow()
    for a in assets:
        base = _mock_metrics(a)
        for d in range(days, 0, -1):
            ts = now - timedelta(days=d)
            factor = 0.72 + _rng(f"hist-{a.id}-{d}").random() * 0.55  # 0.72 ~ 1.27
            for name, value in base.items():
                v = round(min(99.9, max(1.0, value * factor)), 1)
                db.add(CmsMetric(
                    asset_id=a.id, namespace=a.cms_namespace or "", metric_name=name,
                    value=v, unit=_METRIC_UNIT.get(name, "%"), synthetic=True, timestamp=ts,
                ))
                inserted += 1
    db.commit()
    return {"inserted": inserted, "assets": len(assets), "days": days}


def trends_ops(db: Session, days: int = 7) -> dict:
    """运维趋势：按天聚合事件 / 告警 / 严重级别 / MTTR / 静默 / 抑制。"""
    from datetime import timedelta as _td
    from app.models.models import Alert, Incident

    days = max(1, min(days, 90))
    today = datetime.utcnow().date()
    start = datetime.utcnow() - _td(days=days)
    buckets: dict[str, dict] = {}
    order = []
    for i in range(days - 1, -1, -1):
        d = (today - _td(days=i)).isoformat()
        buckets[d] = {"date": d, "incidents": 0, "alerts": 0, "critical": 0, "warning": 0,
                      "resolved": 0, "mttr_avg_sec": None, "silenced": 0, "suppressed": 0, "_mttr": []}
        order.append(d)

    for inc in db.query(Incident).filter(Incident.started_at >= start).all():
        key = inc.started_at.date().isoformat() if inc.started_at else None
        if key in buckets:
            buckets[key]["incidents"] += 1
    for inc in db.query(Incident).filter(Incident.resolved_at >= start).all():
        if inc.resolved_at and inc.started_at:
            key = inc.resolved_at.date().isoformat()
            if key in buckets:
                buckets[key]["resolved"] += 1
                buckets[key]["_mttr"].append(max(0.0, (inc.resolved_at - inc.started_at).total_seconds()))
    for a in db.query(Alert).filter(Alert.created_at >= start).all():
        key = a.created_at.date().isoformat() if a.created_at else None
        if key not in buckets:
            continue
        buckets[key]["alerts"] += 1
        sev = (a.severity or "").lower()
        if sev in ("critical", "error"):
            buckets[key]["critical"] += 1
        elif sev == "warning":
            buckets[key]["warning"] += 1
        if getattr(a, "silenced", False):
            buckets[key]["silenced"] += 1
        if getattr(a, "suppressed", False):
            buckets[key]["suppressed"] += 1

    daily = []
    total_inc = total_alerts = total_resolved = 0
    all_mttr: list[float] = []
    for d in order:
        b = buckets[d]
        if b["_mttr"]:
            b["mttr_avg_sec"] = int(sum(b["_mttr"]) / len(b["_mttr"]))
            all_mttr.extend(b["_mttr"])
        total_inc += b["incidents"]
        total_alerts += b["alerts"]
        total_resolved += b["resolved"]
        b.pop("_mttr", None)
        daily.append(b)
    return {
        "window_days": days,
        "daily": daily,
        "totals": {
            "incidents": total_inc, "alerts": total_alerts, "resolved": total_resolved,
            "avg_mttr_sec": int(sum(all_mttr) / len(all_mttr)) if all_mttr else None,
        },
    }


def trends_metric(db: Session, asset_id: str, metric: str, days: int = 7) -> dict:
    days = max(1, min(days, 90))
    since = datetime.utcnow() - timedelta(days=days)
    rows = (db.query(CmsMetric)
            .filter(CmsMetric.asset_id == asset_id, CmsMetric.metric_name == metric, CmsMetric.timestamp >= since)
            .order_by(CmsMetric.timestamp.asc()).all())
    available = [r[0] for r in db.query(CmsMetric.metric_name).filter(CmsMetric.asset_id == asset_id)
                 .distinct().order_by(CmsMetric.metric_name.asc()).all()]
    return {
        "asset_id": asset_id, "metric": metric, "window_days": days,
        "available_metrics": available,
        "points": [{"ts": r.timestamp.isoformat() if r.timestamp else None,
                    "value": r.value, "synthetic": bool(r.synthetic)} for r in rows],
        "has_synthetic": any(r.synthetic for r in rows),
    }
