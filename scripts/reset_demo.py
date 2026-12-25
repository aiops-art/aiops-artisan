#!/usr/bin/env python3
"""清理演示/事务数据（保留配置：SLO、变更窗口、SSO、通知渠道、app_settings、资产）。
用法：python3 scripts/reset_demo.py            # 预览（dry-run）
      python3 scripts/reset_demo.py --yes      # 执行（先自动备份到 backups/）
"""
import argparse
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "backend" / "aiops_artisan.db"
TABLES = ["alerts", "evidences", "incidents", "remediation_actions", "remediation_plans", "ops_runs",
          "inspection_runs", "ai_reports", "change_events", "silences", "incident_feedback", "inbound_webhook_logs"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="确认执行删除（默认只预览）")
    ap.add_argument("--db", default=str(DB))
    args = ap.parse_args()
    dbp = Path(args.db)
    if not dbp.exists():
        print(f"DB 不存在：{dbp}")
        sys.exit(1)
    conn = sqlite3.connect(dbp)
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts = {}
    for t in TABLES:
        if t in tables:
            counts[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
    print("将清理的表与行数：")
    for t, c in counts.items():
        print(f"  {t:22s} {c}")
    print(f"合计 {sum(counts.values())} 行；保留：assets/cms_metrics/asset_alerts/slos/change_windows/notification_channels/app_settings/audit_logs/runbooks")
    if not args.yes:
        print("\n预览模式（未删除）。加 --yes 执行。")
        return
    backup = subprocess.run([sys.executable, str(ROOT / "scripts" / "backup_db.py")], capture_output=True, text=True)
    print(backup.stdout.strip() or backup.stderr.strip())
    deleted = {}
    for t in TABLES:
        if t in tables:
            deleted[t] = conn.execute(f"DELETE FROM {t}").rowcount
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    print("已删除：", deleted)


if __name__ == "__main__":
    main()
