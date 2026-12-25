#!/usr/bin/env bash
# 安装/查看/卸载每日 03:00 的 SQLite 备份定时任务（当前用户 crontab）。
# 用法：scripts/install_backup_schedule.sh [--print|--remove|--install]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LINE="0 3 * * * cd \"$ROOT\" && /usr/bin/env python3 scripts/backup_db.py --keep 14 >> \"$ROOT/backups/backup.log\" 2>&1"
mkdir -p "$ROOT/backups"
case "${1:---install}" in
  --print) echo "$LINE" ;;
  --remove)
    (crontab -l 2>/dev/null | grep -v "scripts/backup_db.py" || true) | crontab -
    echo "removed backup schedule"
    ;;
  --install)
    (crontab -l 2>/dev/null | grep -v "scripts/backup_db.py" || true; echo "$LINE") | crontab -
    echo "installed: $LINE"
    crontab -l | grep backup_db || true
    ;;
  *) echo "usage: $0 [--print|--remove|--install]"; exit 1 ;;
esac
