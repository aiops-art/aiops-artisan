"""SLO / SLA 指标与统计：可用性、MTTA、MTTR、SLA 达成率、错误预算与燃烧率。"""
import csv
import io
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models.models import Evidence, Incident, Slo


def _ack_time(db: Session, inc_id: int) -> datetime | None:
    rows = (db.query(Evidence)
            .filter(Evidence.incident_id == inc_id, Evidence.type == "action")
            .order_by(Evidence.id.asc()).all())
    for e in rows:
        if "acknowledged" in (e.content or "").lower():
            return e.created_at
    return None


def _incident_row(db: Session, inc: Incident, now: datetime) -> dict:
    ack = _ack_time(db, inc.id)
    start = inc.started_at
    end = inc.resolved_at or now
    mtta_sec = max(0, (ack - start).total_seconds()) if (ack and start) else None
    mttr_sec = max(0, (inc.resolved_at - start).total_seconds()) if (inc.resolved_at and start) else None
    dur_min = max(0, (end - start).total_seconds() / 60) if start else 0.0
    return {
        "id": inc.id, "title": inc.title, "service": inc.service, "severity": inc.severity,
        "status": inc.status, "started_at": start, "resolved_at": inc.resolved_at,
        "mtta_sec": mtta_sec, "mttr_sec": mttr_sec, "duration_min": round(dur_min, 2),
        "open": inc.resolved_at is None,
    }


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _downtime_minutes(rs: list[dict], since: datetime, now: datetime) -> float:
    """事件时长按时间区间并集计算（并发事件不重复扣减，裁剪到统计窗口）。"""
    ivs: list[tuple[datetime, datetime]] = []
    for r in rs:
        st = r.get("started_at")
        if not st:
            continue
        en = r.get("resolved_at") or now
        st2, en2 = max(st, since), min(en, now)
        if en2 > st2:
            ivs.append((st2, en2))
    if not ivs:
        return 0.0
    ivs.sort(key=lambda x: x[0])
    total = 0.0
    cs, ce = ivs[0]
    for s2, e2 in ivs[1:]:
        if s2 <= ce:
            ce = max(ce, e2)
        else:
            total += (ce - cs).total_seconds() / 60
            cs, ce = s2, e2
    total += (ce - cs).total_seconds() / 60
    return total


def compute_overview(db: Session, days: int = 30, now: datetime | None = None) -> dict:
    now = now or datetime.utcnow()
    days = max(1, min(int(days), 365))
    since = now - timedelta(days=days)
    total_min = days * 24 * 60
    incs = [i for i in db.query(Incident).all() if i.started_at and i.started_at >= since]
    rows = [_incident_row(db, i, now) for i in incs]

    def _agg(rs: list[dict], avail_target: float = 99.9, mtta_target: int = 5, mttr_target: int = 30) -> dict:
        total = len(rs)
        resolved = [r for r in rs if not r["open"]]
        mtta_min_avg = _avg([r["mtta_sec"] / 60 for r in rs if r["mtta_sec"] is not None])
        mttr_min_avg = _avg([r["mttr_sec"] / 60 for r in resolved if r["mttr_sec"] is not None])
        downtime_min = _downtime_minutes(rs, since, now)
        availability = round(max(0.0, 100.0 * (1 - downtime_min / total_min)), 3)
        allowed_min = total_min * (100 - avail_target) / 100
        consumed = min(downtime_min, allowed_min) if allowed_min > 0 else downtime_min
        remaining_pct = round(max(0.0, (allowed_min - downtime_min) / allowed_min * 100), 1) if allowed_min > 0 else 0.0
        burn_rate = round(downtime_min / allowed_min, 3) if allowed_min > 0 else (0.0 if downtime_min == 0 else 999.0)
        # 口径一致：未确认（mtta None）= 未达标，避免 mtta_ok 与 sla_within / sla_compliance 口径打架
        mtta_ok = sum(1 for r in rs if r["mtta_sec"] is not None and r["mtta_sec"] / 60 <= mtta_target)
        mttr_ok = sum(1 for r in rs if (r["mttr_sec"] is not None and r["mttr_sec"] / 60 <= mttr_target))
        within = 0
        for r in rs:
            ok_mtta = r["mtta_sec"] is not None and r["mtta_sec"] / 60 <= mtta_target
            age_min = r["duration_min"]
            ok_mttr = (r["mttr_sec"] / 60 <= mttr_target) if r["mttr_sec"] is not None else (age_min <= mttr_target)
            if ok_mtta and ok_mttr:
                within += 1
        compliance = round(100.0 * within / total, 1) if total else 100.0
        return {
            "incidents": total, "resolved": len(resolved), "open": total - len(resolved),
            "critical": sum(1 for r in rs if r["severity"] == "critical"),
            "mtta_avg_min": mtta_min_avg, "mttr_avg_min": mttr_min_avg,
            "downtime_min": round(downtime_min, 2), "availability_pct": availability,
            "availability_target_pct": avail_target,
            "budget_minutes": round(allowed_min, 2), "budget_consumed_minutes": round(consumed, 2),
            "budget_remaining_pct": remaining_pct, "burn_rate": burn_rate,
            "mtta_target_min": mtta_target, "mttr_target_min": mttr_target,
            "mtta_ok": mtta_ok, "mttr_ok": mttr_ok, "sla_within": within,
            "sla_compliance_pct": compliance,
            "availability_ok": availability >= avail_target,
        }

    slos_out = []
    slos = db.query(Slo).filter(Slo.enabled == True).order_by(Slo.id).all()  # noqa: E712
    for s in slos:
        svc = (s.service or "*").strip().lower()
        rs = rows if svc in ("*", "all") else [r for r in rows if r["service"].lower() == svc]
        agg = _agg(rs, s.availability_target, s.mtta_target_min, s.mttr_target_min)
        status = "breached" if agg["burn_rate"] >= 1 or not agg["availability_ok"] else ("at_risk" if agg["burn_rate"] >= 0.75 else "ok")
        if agg["incidents"] == 0:
            status = "ok"
        slos_out.append({"id": s.id, "name": s.name, "service": s.service, "window_days": s.window_days,
                         "status": status, **agg})

    # 服务维度统计（不论是否配了 SLO）
    services = sorted({r["service"] for r in rows})
    svc_stats = []
    slo_services = {(s.service or "").strip().lower() for s in slos}
    for svc in services:
        rs = [r for r in rows if r["service"] == svc]
        agg = _agg(rs)
        has_slo = svc.lower() in slo_services
        svc_stats.append({"service": svc, "target_source": ("slo" if has_slo else "default"), **agg})
    svc_stats.sort(key=lambda x: (-x["incidents"], -(x["mttr_avg_min"] or 0)))

    # 日维度趋势
    daily_map: dict[str, dict] = {}
    _d = since.date()
    _end = now.date()
    while _d <= _end:
        ds = _d.isoformat()
        daily_map[ds] = {"date": ds, "incidents": 0, "resolved": 0, "critical": 0, "mttr_sum": 0.0, "mttr_n": 0}
        _d += timedelta(days=1)
    for r in rows:
        d = r["started_at"].date().isoformat()
        if d not in daily_map:
            continue
        daily_map[d]["incidents"] += 1
        if r["severity"] == "critical":
            daily_map[d]["critical"] += 1
        if r["resolved_at"]:
            daily_map[d]["resolved"] += 1
            if r["mttr_sec"] is not None:
                daily_map[d]["mttr_sum"] += r["mttr_sec"] / 60
                daily_map[d]["mttr_n"] += 1
    daily = []
    for d in sorted(daily_map):
        x = daily_map[d]
        daily.append({"date": d, "incidents": x["incidents"], "resolved": x["resolved"], "critical": x["critical"],
                      "mttr_avg_min": round(x["mttr_sum"] / x["mttr_n"], 2) if x["mttr_n"] else None})

    overall = _agg(rows)
    overall.update({"window_days": days, "generated_at": now.isoformat(),
                    "services": len(services), "slos_configured": len(slos)})
    return {"window_days": days, "generated_at": now.isoformat(), "overall": overall,
            "slos": slos_out, "services": svc_stats, "daily": daily,
            "note": "可用性按事件未解决时长区间并集估算（demo 口径）；MTTA 取首次 acknowledged 证据时间（未确认 = 不达标），MTTR 取 resolved_at-started_at"}


def export_csv(db: Session, days: int = 30) -> str:
    data = compute_overview(db, days)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["scope", "name", "window_days", "incidents", "resolved", "open", "mtta_avg_min", "mttr_avg_min",
                "availability_pct", "availability_target_pct", "sla_compliance_pct", "budget_remaining_pct", "burn_rate", "status"])
    o = data["overall"]
    w.writerow(["overall", "all", data["window_days"], o["incidents"], o["resolved"], o["open"], o["mtta_avg_min"],
                o["mttr_avg_min"], o["availability_pct"], o["availability_target_pct"], o["sla_compliance_pct"],
                o["budget_remaining_pct"], o["burn_rate"], "ok" if o["availability_ok"] else "breached"])
    for s in data["slos"]:
        w.writerow(["slo", s["name"], s["window_days"], s["incidents"], s["resolved"], s["open"], s["mtta_avg_min"],
                    s["mttr_avg_min"], s["availability_pct"], s["availability_target_pct"], s["sla_compliance_pct"],
                    s["budget_remaining_pct"], s["burn_rate"], s["status"]])
    for s in data["services"]:
        w.writerow(["service", s["service"], data["window_days"], s["incidents"], s["resolved"], s["open"], s["mtta_avg_min"],
                    s["mttr_avg_min"], s["availability_pct"], s["availability_target_pct"], s["sla_compliance_pct"],
                    s["budget_remaining_pct"], s["burn_rate"], "ok" if s["availability_ok"] else "breached"])
    return buf.getvalue()


def slo_to_dict(s: Slo) -> dict:
    return {"id": s.id, "name": s.name, "service": s.service, "availability_target": s.availability_target,
            "mtta_target_min": s.mtta_target_min, "mttr_target_min": s.mttr_target_min,
            "window_days": s.window_days, "enabled": s.enabled,
            "created_at": s.created_at.isoformat() if s.created_at else None}
