"""B4 批量 1-4 质量回归：误报反馈回流 / 自监控 / 保留清理 / 前端交互。"""
import os
import sys
import tempfile
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(prefix="artisan-b4-"), "test.db")
os.environ["AUTH_ENABLED"] = "false"
os.environ["COLLECTOR_DEMO"] = "false"
os.environ["LLM_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"

ROOT = Path(__file__).resolve().parents[2]
BACK = ROOT / "backend"


def test_feedback_tuning_closure():
    from app.core.db import Base, engine, SessionLocal
    from app.models import models
    Base.metadata.create_all(bind=engine)
    from app.integrations.base import NormalizedAlert
    from app.models.models import Alert, Incident, IncidentFeedback
    from app.services import feedback_tuning, tuning_service
    from app.services.incident_engine import ingest_normalized_alerts

    db = SessionLocal()
    svc = "b4-feedback-svc"
    db.query(IncidentFeedback).filter(IncidentFeedback.created_by == "b4test").delete(synchronize_session=False)
    db.query(Incident).filter(Incident.service == svc).delete(synchronize_session=False)
    db.query(Alert).filter(Alert.service == svc).delete(synchronize_session=False)
    db.commit()

    assert feedback_tuning.adjust_confidence(db, svc, "CpuHigh", 80)[1]["penalty"] == 0

    def emit(tag):
        item = NormalizedAlert(alertname="B4FeedbackCpuHigh", service=svc,
                               summary="cpu high" + tag, description="test",
                               fingerprint=f"b4-{tag}")
        res = ingest_normalized_alerts(db, "b4test", [item])
        inc = db.get(Incident, res["new_incidents"][0] if res["new_incidents"] else res["incident_ids"][0])
        return inc

    for i in range(3):
        inc = emit(str(i))
        db.add(IncidentFeedback(incident_id=inc.id, verdict="false_positive",
                                reason="noise", created_by="b4test"))
    db.commit()

    stats = feedback_tuning.feedback_stats(db, service=svc)
    assert stats["total"] >= 3 and stats["false_positive_rate"] >= 90
    adjusted, info = feedback_tuning.adjust_confidence(db, svc, inc.root_cause, 80)
    assert info["penalty"] > 0 and adjusted < 80

    inc2 = emit("after-fb")
    assert inc2.confidence <= 80
    assert "误报反馈回流" in (inc2.summary or "")

    s = tuning_service.suggestions(db, days=30)
    assert s["confidence_penalty"] > 0
    assert any(x["type"] == "confidence_adjustment" for x in s["suggestions"])

    db.query(IncidentFeedback).filter(IncidentFeedback.created_by == "b4test").delete(synchronize_session=False)
    db.query(Incident).filter(Incident.service == svc).delete(synchronize_session=False)
    db.query(Alert).filter(Alert.service == svc).delete(synchronize_session=False)
    db.commit()
    db.close()
    print("PASS feedback_tuning_closure")


def test_self_monitor_and_retention():
    mf = (BACK / "app/api/metrics_routes.py").read_text(encoding="utf-8")
    assert "/health/live" in mf and "/health/ready" in mf
    ms = (BACK / "app/services/metrics_service.py").read_text(encoding="utf-8")
    for gauge in ("aiops_db_healthy", "aiops_host_mem_available_bytes", "aiops_host_disk_free_bytes"):
        assert gauge in ms
    sc = (ROOT / "scripts/self_check.sh").read_text(encoding="utf-8")
    assert "notify" in sc.lower()
    ret = (ROOT / "scripts/retention_prune.sh").read_text(encoding="utf-8")
    assert "maintenance/prune" in ret and "dry_run" in ret
    print("PASS self_monitor_and_retention")


def test_frontend_interaction_polish():
    js = (ROOT / "frontend/app.js").read_text(encoding="utf-8")
    assert "localStorage" in js and "persistFilter" in js
    assert "showError" in js and "emptyState" in js
    print("PASS frontend_interaction_polish")


if __name__ == "__main__":
    test_feedback_tuning_closure()
    test_self_monitor_and_retention()
    test_frontend_interaction_polish()
    print("B4 ALL PASSED")
