"""本机 ansible-runner worker 测试：真实 ansible-playbook（connection=local）执行 + assert 拦截 + 路径防穿越。"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-ansible-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["REMEDIATION_MODE"] = "executable"
os.environ["OPS_LOCAL_ANSIBLE"] = "true"
os.environ["OPS_ANSIBLE_TIMEOUT"] = "60"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import ansible_worker, notifier  # noqa: E402

settings.demo_risk_bypass = True  # 本地测试：允许无通知渠道时演示 IM 审批
client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


ok, why = ansible_worker.available()
if not ok:
    print(f"SKIP  ansible-runner 不可用：{why}")
    sys.exit(0)

check("worker.available", ok)
check("worker.playbook_exists", (ansible_worker.PLAYBOOK_DIR / "restart_service.yml").is_file())
check("worker.path_guard", ansible_worker._resolve_playbook("../services/ops_service.py") is None
      and ansible_worker._resolve_playbook("playbooks/restart_service.yml") is not None)

# 未配置通知渠道 → sent=false → 演示 IM 审批可用
notifier.notify_text = lambda db, title, text, **kw: {"sent": False, "provider": None, "reason": "test"}

# 1) 真实 ansible-playbook 执行（高危 + 演示审批）
db = SessionLocal(); from app.models.models import Incident; inc=Incident(title='ansible-test',severity='warning',status='open',service='nginx'); db.add(inc); db.commit(); db.refresh(inc); inc_id=inc.id; db.close()
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-01",
                                       "params": {"service": "nginx"}, "requested_by": "alice", "incident_id": inc_id})
run = r.json()
check("api.pending", r.status_code == 200 and run["status"] == "pending_approval" and run["risk"] == "high")
r = client.post(f"/api/ops/runs/{run['id']}/demo-approve")
done = r.json()
check("ansible.succeeded", r.status_code == 200 and done["status"] == "succeeded" and done["exit_code"] == 0, r.text[:300])
check("ansible.not_simulated", done["simulated"] is False and done["executor"] == "local_ansible")
out = done["output"]
check("ansible.header", "[本机 ansible-runner worker]" in out and "status=successful" in out and "artifact_dir=.ansible_runs/run_" in out)
check("ansible.no_local_path", "/Users/" not in out and Path.home().name not in out and "/Documents/" not in out)
check("ansible.play_recap", "PLAY RECAP" in out and "failed=0" in out and "ok=4" in out)
check("ansible.debug_msg", "已演练重启服务 nginx" in out and "connection=local" in out)
marker = Path("/tmp/aiops-artisan-ansible/restart_nginx.log")
check("ansible.marker_file", marker.is_file() and "service=nginx" in marker.read_text())
check("ansible.artifact_dir", (BACKEND / ".ansible_runs" / f"run_{run['id']}").is_dir())
check("ansible.duration", done["duration_ms"] >= 800, str(done["duration_ms"]))

# 2) playbook assert 拦截核心服务 sshd（真实失败路径）
r = client.post("/api/ops/runs", json={"template_id": "restart_service", "target": "web-01",
                                       "params": {"service": "sshd"}, "requested_by": "alice", "incident_id": inc_id})
bad = r.json()
r = client.post(f"/api/ops/runs/{bad['id']}/demo-approve")
bad2 = r.json()
check("ansible.assert_blocked", bad2["status"] == "failed" and bad2["exit_code"] != 0, str(bad2)[:300])
check("ansible.assert_message", "非法或不安全的服务名" in bad2["output"] and "sshd" in bad2["output"])
check("ansible.assert_no_marker", not Path("/tmp/aiops-artisan-ansible/restart_sshd.log").exists())

# 3) 其他类型仍走模拟器（flag 只影响 ansible）
r = client.post("/api/ops/runs", json={"template_id": "disk_usage", "target": "web-01"})
low = r.json()
check("sim.unchanged", low["status"] == "succeeded" and low["simulated"] is True and low["executor"] == "simulator")

print(f"\nansible-runner worker 全部通过：{len(PASSED)} 项")
