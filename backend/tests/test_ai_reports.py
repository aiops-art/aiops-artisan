"""AI 报告（资产巡检 / 故障复盘）冒烟测试：python3 tests/test_ai_reports.py"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-ai-"), "test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.core.config import settings  # noqa: E402
from app.services import ai_report_service  # noqa: E402

client = TestClient(app)
PASSED = []


def check(name, cond, detail=""):
    if not cond:
        print(f"FAIL  {name}  {detail}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"ok    {name}")


# ---------- 准备数据 ----------
client.post("/api/assets/seed")
client.post("/api/demo/seed")
incidents = client.get("/api/incidents").json()
checkout = [i for i in incidents if i["service"] == "checkout-api" and i["cluster"] == "prod-k8s"][0]
node = [i for i in incidents if i["service"] == "node"][0]
asset_id = client.get("/api/assets").json()[0]["id"]

# ---------- 1. 资产健康巡检报告（模板降级） ----------
r = client.post("/api/ai/reports", json={"type": "asset_health"})
check("asset_report.create", r.status_code == 200, r.text[:300])
rep = r.json()
check("asset_report.fallback", rep["fallback"] is True and rep["model"] == "")
st = rep["structured"]
check("asset_report.structured", isinstance(st.get("health_score"), int) and "risk_items" in st
      and isinstance(st.get("recommendations"), list) and st.get("scope", {}).get("assets", 0) >= 1, str(st)[:300])
check("asset_report.markdown", "云资产健康巡检报告" in rep["content_md"] and "风险清单" in rep["content_md"])
check("asset_report.risk_items", any(x.get("metric") == "mem" for x in st["risk_items"]), str(st["risk_items"])[:200])
rid_asset = rep["id"]

r = client.post("/api/ai/reports", json={"type": "asset_health", "params": {"asset_ids": [asset_id]}})
rep2 = r.json()
check("asset_report.scoped", r.status_code == 200 and rep2["structured"]["scope"]["assets"] == 1, str(rep2["structured"].get("scope")))
check("asset_report.target_id", rep2["target_id"] == asset_id)

# ---------- 2. 故障复盘报告（模板降级） ----------
r = client.post("/api/ai/reports", json={"type": "incident_fault", "target_id": str(checkout["id"])})
check("fault_report.create", r.status_code == 200, r.text[:300])
fr = r.json()
check("fault_report.type", fr["type"] == "incident_fault" and fr["target_type"] == "incident" and fr["target_id"] == str(checkout["id"]))
check("fault_report.fallback", fr["fallback"] is True and fr["model"] == "")
fs = fr["structured"]
check("fault_report.timeline", isinstance(fs.get("timeline"), list) and len(fs["timeline"]) >= 3, str(fs.get("timeline"))[:200])
check("fault_report.metrics", fs["metrics"]["mttd_sec"] is not None and "mtta_sec" in fs["metrics"] and "mttr_sec" in fs["metrics"], str(fs["metrics"]))
check("fault_report.change_corr", fs["change_correlation"]["suspected"] is True
      and any("v1.4.2" in c.get("version", "") for c in fs["change_correlation"]["changes"]), str(fs["change_correlation"])[:200])
check("fault_report.actions", len(fs.get("action_items", [])) >= 2, str(fs.get("action_items"))[:200])
check("fault_report.similar", isinstance(fs.get("similar_incidents"), list))
check("fault_report.markdown", "故障复盘报告" in fr["content_md"] and "时间线" in fr["content_md"] and "MTTD" in fr["content_md"])
rid_fault = fr["id"]

# 无变更的事件：change_correlation.suspected = False
r = client.post("/api/ai/reports", json={"type": "incident_fault", "target_id": str(node["id"])})
check("fault_report.no_change", r.status_code == 200 and r.json()["structured"]["change_correlation"]["suspected"] is False, r.text[:200])

# ack 之后 MTTA 有值
client.post(f"/api/incidents/{checkout['id']}/ack")
r = client.post("/api/ai/reports", json={"type": "incident_fault", "target_id": str(checkout["id"])})
check("fault_report.mtta_after_ack", r.json()["structured"]["metrics"]["mtta_sec"] is not None, str(r.json()["structured"]["metrics"]))

# ---------- 3. 参数校验 ----------
check("report.invalid_type", client.post("/api/ai/reports", json={"type": "nope"}).status_code == 400)
check("report.fault_no_target", client.post("/api/ai/reports", json={"type": "incident_fault"}).status_code == 400)
check("report.fault_missing_incident", client.post("/api/ai/reports", json={"type": "incident_fault", "target_id": "999999"}).status_code == 400)
check("report.fault_bad_target", client.post("/api/ai/reports", json={"type": "incident_fault", "target_id": "abc"}).status_code == 400)

# ---------- 4. 历史列表 / 详情 / 删除 ----------
lst = client.get("/api/ai/reports").json()
check("reports.list", len(lst) >= 4 and all("content_md" not in x for x in lst), str(len(lst)))
lst_fault = client.get("/api/ai/reports", params={"type": "incident_fault"}).json()
check("reports.filter_type", lst_fault and all(x["type"] == "incident_fault" for x in lst_fault))
lst_target = client.get("/api/ai/reports", params={"type": "incident_fault", "target_id": str(checkout["id"])}).json()
check("reports.filter_target", len(lst_target) >= 1 and all(x["target_id"] == str(checkout["id"]) for x in lst_target))
check("reports.limit", len(client.get("/api/ai/reports", params={"limit": 2}).json()) == 2)

d = client.get(f"/api/ai/reports/{rid_fault}").json()
check("report.detail", d["id"] == rid_fault and "content_md" in d and d["structured"].get("metrics"))
check("report.detail_404", client.get("/api/ai/reports/999999").status_code == 404)
check("report.delete", client.delete(f"/api/ai/reports/{rid_asset}").json()["ok"] is True)
check("report.delete_404", client.delete("/api/ai/reports/999999").status_code == 404)
check("report.deleted_gone", client.get(f"/api/ai/reports/{rid_asset}").status_code == 404)

# ---------- 5. LLM 路径（monkeypatch chat）----------
orig_chat = ai_report_service.chat
try:
    settings.llm_enabled = True
    settings.llm_model = "mock-model"
    settings.llm_provider = "openai_compatible"

    def fake_ok(system, user):
        if "试点" in user or "巡检" in system or "巡检" in user:
            payload = {
                "health_score": 77, "summary": "LLM summary", "risk_items": [
                    {"asset_id": "x", "severity": "warning", "metric": "cpu", "value": 90, "issue": "cpu high", "suggestion": "scale"}],
                "recommendations": ["LLM rec 1", "LLM rec 2"], "content_md": "# LLM 巡检报告\n内容"
            }
        else:
            payload = {
                "title": "LLM 复盘", "impact": "LLM impact", "root_cause_ai": "LLM root cause",
                "change_correlation": "LLM 变更判断", "response_review": "LLM 处置评价",
                "action_items": [{"title": "T1", "priority": "high", "type": "prevention"}],
                "content_md": "# LLM 复盘报告"
            }
        return {"ok": True, "text": "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"}

    ai_report_service.chat = fake_ok
    r = client.post("/api/ai/reports", json={"type": "asset_health"})
    j = r.json()
    check("llm.asset_report", r.status_code == 200 and j["fallback"] is False and j["model"] == "mock-model"
          and j["structured"]["health_score"] == 77 and j["content_md"].startswith("# LLM 巡检报告"), r.text[:200])

    r = client.post("/api/ai/reports", json={"type": "incident_fault", "target_id": str(checkout["id"])})
    j = r.json()
    check("llm.fault_report", r.status_code == 200 and j["fallback"] is False
          and j["structured"]["root_cause_ai"] == "LLM root cause"
          and j["structured"]["action_items"][0]["title"] == "T1"
          and j["content_md"].startswith("# LLM 复盘报告"), r.text[:200])

    # LLM 返回非 JSON → 自动降级
    ai_report_service.chat = lambda s, u: {"ok": True, "text": "sorry I cannot output json"}
    r = client.post("/api/ai/reports", json={"type": "asset_health"})
    j = r.json()
    check("llm.bad_json_fallback", r.status_code == 200 and j["fallback"] is True and j["model"] == ""
          and "云资产健康巡检报告" in j["content_md"], r.text[:200])

    # LLM 缺字段 → 自动降级
    ai_report_service.chat = lambda s, u: {"ok": True, "text": json.dumps({"summary": "only summary"})}
    r = client.post("/api/ai/reports", json={"type": "incident_fault", "target_id": str(checkout["id"])})
    check("llm.missing_keys_fallback", r.status_code == 200 and r.json()["fallback"] is True, r.text[:200])

    # LLM 调用失败 → 自动降级
    ai_report_service.chat = lambda s, u: {"ok": False, "reason": "timeout"}
    r = client.post("/api/ai/reports", json={"type": "asset_health"})
    check("llm.error_fallback", r.status_code == 200 and r.json()["fallback"] is True)
finally:
    ai_report_service.chat = orig_chat
    settings.llm_enabled = False

# ---------- 6. 审计 ----------
actions = [a["action"] for a in client.get("/api/audit?limit=200").json()]
check("audit.ai_report", actions.count("ai.report.generate") >= 5 and "ai.report.delete" in actions, str(actions[:10]))

print("\n========== AI 报告全部通过：%d 项 ==========" % len(PASSED))
