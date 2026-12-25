#!/usr/bin/env python3
"""SQLite 在线备份：用 sqlite3 backup API 拷贝 DB 到 backups/，保留最近 N 份。

用法：
  python3 scripts/backup_db.py                     # 默认 DB=backend/aiops_artisan.db，保留 14 份
  python3 scripts/backup_db.py --keep 30
  python3 scripts/backup_db.py --db /path/to.db --out-dir /path/to/backups
"""
import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(ROOT / "backend" / "aiops_artisan.db"))
    ap.add_argument("--out-dir", default=str(ROOT / "backups"))
    ap.add_argument("--keep", type=int, default=14)
    args = ap.parse_args()

    src = Path(args.db)
    if not src.exists():
        print(f"DB not found: {src}")
        sys.exit(1)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    dst = out_dir / f"{src.stem}-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"

    s = sqlite3.connect(str(src))
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)  # 在线热备，不阻塞读写
    finally:
        d.close()
        s.close()

    backups = sorted(out_dir.glob(f"{src.stem}-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    removed = []
    for old in backups[args.keep:]:
        old.unlink()
        removed.append(old.name)
    print(f"backup ok: {dst} ({dst.stat().st_size} bytes), kept={min(len(backups), args.keep)}, removed={len(removed)}")


if __name__ == "__main__":
    main()
