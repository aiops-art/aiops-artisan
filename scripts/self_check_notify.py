#!/usr/bin/env python3
"""自健康检查失败时走 AIOps Artisan 既有通知渠道（DB 渠道优先，回落 .env 单渠道），带 30 分钟去重。"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.db import SessionLocal
from app.services import notifier

STATE = Path("/var/log/aiops-artisan-selfcheck-alert.state")
COOLDOWN = 1800


def main() -> None:
    now = time.time()
    if STATE.exists() and now - STATE.stat().st_mtime < COOLDOWN:
        print("self_check_notify skipped (cooldown)")
        return
    detail = " ".join(sys.argv[1:])[:600] or "探针失败，详见 /var/log/aiops-artisan-selfcheck.log"
    title = "[AIOps Artisan] 平台自健康检查失败"
    text = f"主机 8.153.168.212 / ai-artisan 自监控异常：\n{detail}"
    db = SessionLocal()
    try:
        res = notifier.notify_text(db, title, text, severity="critical", force=True)
    finally:
        db.close()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.touch()
    print(f"self_check_notify sent={res.get('sent')} reason={res.get('reason', '')}")


if __name__ == "__main__":
    main()
