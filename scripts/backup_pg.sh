#!/usr/bin/env bash
# PostgreSQL 备份：pg_dump -Fc + 源码归档，保留最近 N 份（默认 14）。
# 依赖：.env（或环境变量 PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE）
set -euo pipefail
ROOT="${ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
BK="${BK:-$ROOT/backups/pg}"
TS="$(date +%Y%m%d-%H%M%S)"
KEEP="${KEEP:-14}"
mkdir -p "$BK"

if [[ -f "$ROOT/.env" ]]; then
  set -a; source "$ROOT/.env"; set +a
fi
DSN="${DATABASE_URL:-}"
if [[ "$DSN" == postgresql+psycopg://* ]]; then
  DSN="postgresql://${DSN#postgresql+psycopg://}"
fi
if [[ -z "$DSN" ]]; then
  echo "缺少 DATABASE_URL（postgresql+psycopg://...）" >&2; exit 1
fi

pg_dump -Fc --no-owner --dbname="$DSN" > "$BK/aiops_artisan-$TS.dump"
tar --exclude=".venv" --exclude="backend/.venv" --exclude="__pycache__" --exclude="*.pyc" \
    --exclude="backups" --exclude="*.db" --exclude=".env" --exclude="backend/.runtime_secrets.json" \
    --exclude=".git" --exclude="node_modules" \
    -czf "$BK/source-$TS.tar.gz" -C "$(dirname "$ROOT")" "$(basename "$ROOT")"
(cd "$BK" && shasum -a 256 "aiops_artisan-$TS.dump" "source-$TS.tar.gz" > "SHA256SUMS-$TS" 2>/dev/null || \
  sha256sum "aiops_artisan-$TS.dump" "source-$TS.tar.gz" > "SHA256SUMS-$TS")

for pat in "aiops_artisan-*.dump" "source-*.tar.gz" "SHA256SUMS-*"; do
  ls -1t "$BK"/$pat 2>/dev/null | tail -n +$((KEEP+1)) | while read -r f; do rm -f "$f"; done
done
echo "[$(date +%F_%T)] ok aiops_artisan-$TS.dump $(wc -c < "$BK/aiops_artisan-$TS.dump") bytes"
