#!/usr/bin/env python3
"""从备份恢复数据库（先校验 SQLite 完整性，再备份当前库后覆盖）。
用法：python3 scripts/restore_db.py backups/aiops_artisan-YYYYMMDD-HHMMSS.db [--yes]
"""
import argparse
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "backend" / "aiops_artisan.db"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("backup", help="备份文件路径")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--db", default=str(DB))
    args = ap.parse_args()
    src = Path(args.backup)
    dst = Path(args.db)
    if not src.exists():
        print(f"备份文件不存在：{src}"); sys.exit(1)
    try:
        conn = sqlite3.connect(src)
        ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        inc = conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] if "incidents" in tables else -1
        conn.close()
    except Exception as e:
        print(f"备份文件无法作为 SQLite 打开：{e}"); sys.exit(1)
    print(f"备份校验：integrity_check={ok}，表 {len(tables)} 张，incidents {inc} 行")
    if ok != "ok":
        print("完整性检查未通过，拒绝恢复"); sys.exit(1)
    if not args.yes:
        print("预览模式（未恢复）。加 --yes 执行（会先把当前库备份到 backups/ 再覆盖）。")
        return
    pre = subprocess.run([sys.executable, str(ROOT / "scripts" / "backup_db.py")], capture_output=True, text=True)
    print("恢复前现库备份：", pre.stdout.strip() or pre.stderr.strip())
    shutil.copy2(src, dst)
    conn = sqlite3.connect(dst)
    print("恢复完成，incidents 行数：", conn.execute("SELECT COUNT(*) FROM incidents").fetchone()[0])
    conn.close()


if __name__ == "__main__":
    main()
