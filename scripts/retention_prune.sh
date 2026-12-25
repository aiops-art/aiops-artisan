#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${AIOPS_BASE:-http://127.0.0.1:8200}"
LOG=/var/log/aiops-artisan-retention.log
TS=$(date '+%F %T')
set -a
source "$ROOT/.env"
set +a
DAYS="${RETENTION_DAYS:-90}"
resp=$(curl -sS --max-time 30 -X POST \
  -H "X-API-Token: ${API_TOKEN:-}" \
  "$BASE/api/maintenance/prune?dry_run=false&days=$DAYS")
echo "[$TS] retention days=$DAYS $resp" >> "$LOG"
echo "$resp" | grep -q '"total_deleted"' || { echo "retention prune failed: $resp" >&2; exit 1; }
