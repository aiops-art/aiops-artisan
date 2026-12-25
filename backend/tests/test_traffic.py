"""访问量统计（nginx access log 解析）测试。"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tempfile.mkdtemp(prefix='artisan-traffic-'), 't.db')}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import traffic_service  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


now = datetime.now().astimezone()
ts = lambda d: d.strftime("%d/%b/%Y:%H:%M:%S %z")
UA = "Mozilla/5.0 (Macintosh) Chrome/159"
CURL = "curl/8.7.1"


def line(ip, dt, method, path, status, ua=UA):
    return f'{ip} - - [{ts(dt)}] "{method} {path} HTTP/2.0" {status} 100 "-" "{ua}" "-"\n'


today = now.replace(hour=10, minute=0, second=0, microsecond=0)
yday = today - timedelta(days=1)
logs = "".join([
    line("1.1.1.1", today, "GET", "/", 200),
    line("1.1.1.1", today, "GET", "/app.js?v=20261226k", 200),
    line("1.1.1.1", today, "GET", "/api/incidents", 200),
    line("1.1.1.1", today, "GET", "/api/incidents/12", 200),
    line("2.2.2.2", today, "GET", "/", 200),
    line("2.2.2.2", today, "POST", "/api/auth/demo-login", 200),
    line("2.2.2.2", today, "POST", "/api/auth/demo-login", 429),
    line("3.3.3.3", today, "GET", "/api/incidents/99", 404, CURL),
    line("4.4.4.4", today, "GET", "/", 500),
    line("5.5.5.5", yday, "GET", "/", 200),
    "garbage line without format\n",
])
logp = os.path.join(tempfile.mkdtemp(prefix="artisan-log-"), "access.log")
open(logp, "w").write(logs)
settings.access_log_path = logp

r = client.get("/api/analytics/traffic?days=7")
check("api.200", r.status_code == 200)
d = r.json()
check("available", d["available"] is True and d["days"] == 7)
s = d["summary"]
check("pv", s["pv"] == 3, str(s))                 # 今天 2×"/" + 昨天 1（500 不计 PV）
check("uv", s["uv"] == 3, str(s))                 # 1.1.1.1, 2.2.2.2, 5.5.5.5；4.4.4.4 是 500 不算 PV
check("uv_all", s["uv_all"] == 5, str(s))
check("api", s["api"] == 5, str(s))               # 2+1(404)+2(demo login)
check("static", s["static"] == 1, str(s))  # 带 ?v= 的静态资源也归 static，不计 PV
check("errors", s["err4"] == 2 and s["err5"] == 1, str(s))
check("demo_login", s["demo_login_ok"] == 1 and s["demo_login_429"] == 1, str(s))
check("bot", s["bot_reqs"] == 1, str(s))          # curl UA
check("status_dist", d["status"]["2xx"] == 7 and d["status"]["404"] == 1 and d["status"]["429"] == 1 and d["status"]["5xx"] == 1, str(d["status"]))
check("top_path_norm", any(x["path"] == "GET /api/incidents/{id}" and x["count"] == 2 for x in d["top_paths"]), str(d["top_paths"]))
check("top_ip", d["top_ips"][0]["ip"] == "1.1.1.1" and d["top_ips"][0]["count"] == 4, str(d["top_ips"][:1]))
check("daily_len", len(d["daily"]) == 7 and d["daily"][-1]["pv"] == 2, str(d["daily"][-1]))
check("hourly", sum(d["hourly"]) == 10, str(sum(d["hourly"])))

# days=1 排除昨天
d1 = traffic_service.overview(1)
check("days_filter", d1["summary"]["pv"] == 2 and d1["summary"]["total"] == 9, str(d1["summary"]))

# 日志不存在 → 优雅降级
settings.access_log_path = "/tmp/not-exist-access.log"
r2 = client.get("/api/analytics/traffic?days=7").json()
check("missing_log", r2["available"] is False and "hint" in r2)

# 排除 IP（如自测机）与 /api/health 噪声
settings.access_log_path = logp
settings.traffic_exclude_ips = "4.4.4.4"
dx = traffic_service.overview(7)
check("exclude_ip", dx["summary"]["total"] == 9 and dx["summary"]["excluded_reqs"] == 1 and dx["summary"]["uv_all"] == 4, str(dx["summary"]))
check("exclude_health_path", all("/api/health" not in x["path"] for x in dx["top_paths"]))
settings.traffic_exclude_ips = ""

print(f"\n访问统计全部通过：{len(PASSED)} 项")
