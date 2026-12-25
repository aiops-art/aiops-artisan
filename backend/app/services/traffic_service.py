"""访问量统计：解析 nginx access log（combined 格式）输出 PV/UV/API/状态码/排行。"""
import re
from datetime import datetime, timedelta

from app.core.config import settings

_LINE_RE = re.compile(r'^(\S+) \S+ \S+ \[([^\]]+)\] "([^"]*)" (\d{3}) (\d+) "([^"]*)" "([^"]*)"')
_STATIC_EXT = (".js", ".css", ".svg", ".ico", ".png", ".jpg", ".woff", ".woff2", ".map", ".txt")
_BOT_RE = re.compile(r"bot|spider|crawl|curl|wget|python-requests|httpx|okhttp|headless", re.I)
_ID_SEG_RE = re.compile(r"/\d+(?=/|$)")


def _classify(path: str) -> str:
    p = path.split("?", 1)[0]
    if p.startswith("/api/"):
        return "api"
    if p == "/" or p == "":
        return "page"
    if p.lower().endswith(_STATIC_EXT):
        return "static"
    return "page"


def _norm_path(path: str) -> str:
    p = path.split("?", 1)[0]
    return _ID_SEG_RE.sub("/{id}", p)


def _excluded_ips() -> set:
    raw = getattr(settings, "traffic_exclude_ips", "") or ""
    return {x.strip() for x in raw.split(",") if x.strip()}


def overview(days: int = 7) -> dict:
    days = max(1, min(90, int(days or 7)))
    excluded = _excluded_ips()
    excluded_reqs = 0
    path = settings.access_log_path or ""
    now = datetime.now().astimezone()
    start_day = (now - timedelta(days=days - 1)).date()
    try:
        f = open(path, "r", encoding="utf-8", errors="ignore")
    except Exception as e:
        return {"available": False, "path": path, "days": days, "error": str(e), "hint": "未找到 access log（本地开发可设 ACCESS_LOG_PATH 指向样本日志）"}

    day_map = {}
    for i in range(days):
        d = start_day + timedelta(days=i)
        day_map[str(d)] = {"date": str(d), "pv": 0, "uv_ips": set(), "api": 0, "total": 0, "errors": 0}

    total = 0
    pv = 0
    api = 0
    static = 0
    err4 = err5 = c2 = c3 = 0
    status_detail = {"401": 0, "403": 0, "404": 0, "429": 0}
    uv_all, uv_pv = set(), set()
    bot_reqs = 0
    path_count = {}
    path_method = {}
    ip_count = {}
    ip_ua = {}
    hour_count = [0] * 24
    demo_login_ok = demo_login_429 = 0
    first_dt = last_dt = None

    with f:
        for line in f:
            m = _LINE_RE.match(line)
            if not m:
                continue
            ip, ts, req, status, _bytes, _ref, ua = m.groups()
            if ip in excluded:
                excluded_reqs += 1
                continue
            try:
                dt = datetime.strptime(ts, "%d/%b/%Y:%H:%M:%S %z").astimezone(now.tzinfo)
            except Exception:
                continue
            if dt.date() < start_day or dt.date() > now.date():
                continue
            req_parts = req.split()
            if len(req_parts) < 2:
                continue
            method, raw_path = req_parts[0], req_parts[1]
            st = int(status)
            if 200 <= st < 300:
                c2 += 1
            elif 300 <= st < 400:
                c3 += 1
            kind = _classify(raw_path)
            total += 1
            if first_dt is None or dt < first_dt:
                first_dt = dt
            if last_dt is None or dt > last_dt:
                last_dt = dt
            uv_all.add(ip)
            d = day_map[str(dt.date())]
            d["total"] += 1
            hour_count[dt.hour] += 1
            if kind == "api":
                api += 1
                d["api"] += 1
                if raw_path.startswith("/api/auth/demo-login"):
                    if st == 200:
                        demo_login_ok += 1
                    elif st == 429:
                        demo_login_429 += 1
            elif kind == "static":
                static += 1
            elif kind == "page" and method in ("GET", "HEAD") and st in (200, 304):
                pv += 1
                d["pv"] += 1
                uv_pv.add(ip)
                d["uv_ips"].add(ip)
            if st >= 500:
                err5 += 1
                d["errors"] += 1
            elif st >= 400:
                err4 += 1
                d["errors"] += 1
                if str(st) in status_detail:
                    status_detail[str(st)] += 1
            if _BOT_RE.search(ua or ""):
                bot_reqs += 1
            if kind != "static" and not raw_path.startswith("/api/health") and not raw_path.startswith("/favicon"):
                np = _norm_path(raw_path)
                key = f"{method} {np}"
                path_count[key] = path_count.get(key, 0) + 1
                path_method[key] = method
            ip_count[ip] = ip_count.get(ip, 0) + 1
            ip_ua[ip] = ua or ""

    daily = []
    for k in sorted(day_map):
        d = day_map[k]
        daily.append({"date": d["date"], "pv": d["pv"], "uv": len(d["uv_ips"]), "api": d["api"], "total": d["total"], "errors": d["errors"]})

    top_paths = [{"path": k, "count": v} for k, v in sorted(path_count.items(), key=lambda x: -x[1])[:10]]
    top_ips = []
    for ip, c in sorted(ip_count.items(), key=lambda x: -x[1])[:10]:
        ua = ip_ua.get(ip, "")
        top_ips.append({"ip": ip, "count": c, "ua": (ua[:70] + "…") if len(ua) > 70 else ua, "bot": bool(_BOT_RE.search(ua))})

    return {
        "available": True,
        "days": days,
        "window": {"start": str(start_day), "end": str(now.date()), "first_req": first_dt.strftime("%Y-%m-%d %H:%M:%S") if first_dt else None,
                   "last_req": last_dt.strftime("%Y-%m-%d %H:%M:%S") if last_dt else None},
        "summary": {"pv": pv, "uv": len(uv_pv), "uv_all": len(uv_all), "api": api, "static": static, "total": total,
                    "excluded_ips": sorted(excluded), "excluded_reqs": excluded_reqs,
                    "err4": err4, "err5": err5, "bot_reqs": bot_reqs,
                    "demo_login_ok": demo_login_ok, "demo_login_429": demo_login_429},
        "status": {"2xx": c2, "3xx": c3, "4xx": err4, "5xx": err5, **status_detail},
        "daily": daily,
        "hourly": hour_count,
        "top_paths": top_paths,
        "top_ips": top_ips,
    }
