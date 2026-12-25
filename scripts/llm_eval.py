#!/usr/bin/env python3
"""LLM 真实联调评估：对比「模板降级」与「本地 Ollama / OpenAI 兼容端点」生成的事件故障复盘报告。

用法：
  python3 scripts/llm_eval.py
  LLM_MODEL=deepseek-r1:1.5b LLM_BASE_URL=http://127.0.0.1:11434/v1 python3 scripts/llm_eval.py
输出：控制台对比表 + docs/llm-live-eval.md
"""
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

tmp_db = os.path.join(tempfile.mkdtemp(prefix="artisan-llm-"), "eval.db")
os.environ["DATABASE_URL"] = f"sqlite:///{tmp_db}"
os.environ["AUTH_ENABLED"] = "false"
os.environ["NOTIFY_ENABLED"] = "false"
os.environ["ASSET_DEMO_SEED"] = "false"
os.environ["LLM_ENABLED"] = "false"                      # 先模板
os.environ["LLM_PROVIDER"] = "openai_compatible"
os.environ["LLM_BASE_URL"] = os.environ.get("LLM_BASE_URL", "http://127.0.0.1:11434/v1")
os.environ["LLM_MODEL"] = os.environ.get("LLM_MODEL", "deepseek-r1:1.5b")
os.environ["LLM_TIMEOUT"] = os.environ.get("LLM_TIMEOUT", "120")

from app.core.config import settings  # noqa: E402
from app.core.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402,F401  （导入即建表 / 轻量迁移）
from app.models.models import Incident  # noqa: E402
from app.schemas.schemas import AlertmanagerWebhook  # noqa: E402
from app.services import ai_report_service  # noqa: E402
from app.services.incident_engine import ingest_alertmanager  # noqa: E402


def seed(db) -> Incident:
    payload = AlertmanagerWebhook.model_validate({
        "receiver": "llm-eval", "status": "firing",
        "alerts": [
            {"status": "firing", "labels": {"alertname": "HighMemoryUsage", "severity": "critical",
                                            "service": "checkout-api", "cluster": "prod-k8s",
                                            "namespace": "prod", "instance": "10.0.0.12:9100"},
             "annotations": {"summary": "容器内存使用率 96%，OOM 风险", "description": "container_memory_working_set_bytes 3.8GiB / limit 4GiB"},
             "startsAt": "2026-12-24T01:00:00Z"},
            {"status": "firing", "labels": {"alertname": "HighMemoryUsage", "severity": "warning",
                                            "service": "checkout-api", "cluster": "prod-k8s",
                                            "namespace": "prod", "instance": "10.0.0.13:9100"},
             "annotations": {"summary": "容器内存使用率 91%"},
             "startsAt": "2026-12-24T01:01:00Z"},
        ],
    })
    ingest_alertmanager(db, payload)
    inc = db.query(Incident).order_by(Incident.id.desc()).first()
    # 补一条证据，模拟真实采集
    from app.models.models import Evidence
    db.add(Evidence(incident_id=inc.id, type="metric", source="eval", content="Prometheus container_cpu_throttling: 0.31"))
    db.commit()
    return inc


def summarize(r: dict) -> dict:
    md = r.get("content_md") or ""
    return {
        "id": r.get("id"), "fallback": r.get("fallback"), "model": r.get("model"), "reason": r.get("reason", ""),
        "duration_ms": r.get("duration_ms"), "chars": len(md), "lines": len(md.splitlines()),
        "headings": [ln for ln in md.splitlines() if ln.startswith("#")][:12],
        "excerpt": md[:600],
    }


def main() -> None:
    db = SessionLocal()
    inc = seed(db)
    settings.llm_enabled = False
    t0 = time.time()
    r_fb = ai_report_service.generate_incident_fault(db, inc)
    fb_wall = int((time.time() - t0) * 1000)
    settings.llm_enabled = True
    t0 = time.time()
    r_llm = ai_report_service.generate_incident_fault(db, inc)
    llm_wall = int((time.time() - t0) * 1000)

    fb, llm = summarize(r_fb), summarize(r_llm)
    fb["wall_ms"] = fb_wall
    llm["wall_ms"] = llm_wall
    print(f"model={settings.llm_model} base_url={settings.llm_base_url}")
    print(f"template  : fallback={fb['fallback']} chars={fb['chars']} lines={fb['lines']} wall={fb_wall}ms")
    print(f"llm       : fallback={llm['fallback']} model={llm['model']} chars={llm['chars']} lines={llm['lines']} wall={llm_wall}ms reason={llm.get('reason') or '-'}")

    out = [
        f"# LLM 真实联调评估（{datetime.now().strftime('%Y-%m-%d %H:%M')}）",
        "",
        f"- 端点：`{settings.llm_base_url}` · 模型：`{settings.llm_model}` · 输入事件：故障复盘（checkout-api / HighMemoryUsage，2 条告警 + 1 条指标证据）",
        "",
        "| 指标 | 模板降级（LLM 关闭） | LLM 真实生成 |",
        "| --- | --- | --- |",
        f"| fallback | {fb['fallback']} | {llm['fallback']} |",
        f"| 模型 | - | {llm['model']} |",
        f"| 墙钟耗时 | {fb['wall_ms']} ms | {llm['wall_ms']} ms |",
        f"| 字符数 / 行数 | {fb['chars']} / {fb['lines']} | {llm['chars']} / {llm['lines']} |",
        f"| 章节数 | {len(fb['headings'])} | {len(llm['headings'])} |",
        "",
        "## 模板降级内容节选",
        "```markdown",
        fb["excerpt"],
        "```",
        "",
        "## LLM 生成内容节选",
        "```markdown",
        llm["excerpt"],
        "```",
        "",
    ]
    (ROOT / "docs").mkdir(exist_ok=True)
    out_path = ROOT / "docs" / "llm-live-eval.md"
    out_path.write_text("\n".join(out), encoding="utf-8")
    print("written:", out_path)
    if llm["fallback"]:
        print("WARN: LLM 调用失败或降级，请确认 Ollama 已启动且模型存在：ollama list / ollama serve")
        sys.exit(2)


if __name__ == "__main__":
    main()
