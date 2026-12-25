"""LLM 后台配置（DB 覆盖 env / key 脱敏 / 热生效 / 连通测试 / 审计）测试。"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-llmcfg-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["LLM_API_KEY"] = ""
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.models.models import AuditLog  # noqa: E402
from app.services import llm_adapter, llm_config  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# 1) 默认读 env
r = client.get("/api/settings/llm-config")
check("default.200", r.status_code == 200)
d = r.json()
check("default.env_source", d["source"] == "env" and d["enabled"] is False and d["api_key_set"] is False)
check("default.no_secret_field", "api_key" not in d)

# 2) 保存到 DB（覆盖 env）
r = client.put("/api/settings/llm-config", json={
    "enabled": True, "provider": "deepseek", "base_url": "https://api.deepseek.com/v1",
    "model": "deepseek-chat", "api_key": "sk-secret-abc123", "timeout": 25,
})
check("save.200", r.status_code == 200)
d = r.json()
check("save.masked", d["api_key_set"] is True and "api_key" not in d and "sk-secret" not in r.text)
check("save.db_source", d["source"] == "db" and d["enabled"] is True and d["model"] == "deepseek-chat" and d["timeout"] == 25)

# 3) runtime 生效 + llm_adapter 可用 + /api/settings 反映
cfg = llm_config.runtime_llm()
check("runtime.db_override", cfg["base_url"] == "https://api.deepseek.com/v1" and cfg["api_key"] == "sk-secret-abc123")
check("runtime.adapter_available", llm_adapter.is_available() is True)
s = client.get("/api/settings").json()
check("settings.llm_effective", s["llm"]["model"] == "deepseek-chat" and s["llm"]["provider"] == "deepseek")


# 4) 连通测试打到本地假 OpenAI 兼容服务
class H(BaseHTTPRequestHandler):
    seen_auth = None

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(n)
        H.seen_auth = self.headers.get("Authorization")
        out = json.dumps({"model": "mock-model", "choices": [{"message": {"content": "pong"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


srv = HTTPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
r = client.post("/api/settings/llm-config/test", json={"base_url": f"http://127.0.0.1:{port}/v1", "model": "mock-model"})
check("test.ok", r.status_code == 200 and r.json()["ok"] is True and r.json()["reply"] == "pong", r.text)
check("test.uses_saved_key", H.seen_auth == "Bearer sk-secret-abc123", str(H.seen_auth))
srv.shutdown()

# 5) 连通失败（不可达端点）
r = client.post("/api/settings/llm-config/test", json={"base_url": "http://127.0.0.1:9/v1", "model": "x", "timeout": 3})
check("test.fail", r.status_code == 200 and r.json()["ok"] is False and bool(r.json()["error"]))

# 6) 留空不修改 key；clear_key 清空
r = client.put("/api/settings/llm-config", json={"model": "deepseek-reasoner"})
check("keep_key", r.json()["api_key_set"] is True and llm_config.runtime_llm()["api_key"] == "sk-secret-abc123")
r = client.put("/api/settings/llm-config", json={"clear_key": True})
check("clear_key", r.json()["api_key_set"] is False and llm_config.runtime_llm()["api_key"] == "")
check("clear_key.disable_then_adapter", client.put("/api/settings/llm-config", json={"enabled": False}).json()["enabled"] is False and llm_adapter.is_available() is False)

# 7) 审计
with SessionLocal() as db:
    n = db.query(AuditLog).filter(AuditLog.action == "settings.llm_config_updated").count()
    nt = db.query(AuditLog).filter(AuditLog.action == "settings.llm_config_tested").count()
check("audit.records", n >= 3 and nt >= 2, f"updated={n} tested={nt}")

print(f"\nLLM 后台配置全部通过：{len(PASSED)} 项")
