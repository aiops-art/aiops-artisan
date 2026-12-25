#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BASE="${AIOPS_BASE:-http://127.0.0.1:8200}"
LOG=/var/log/aiops-artisan-selfcheck.log
PY="$ROOT/backend/.venv/bin/python"
[[ -x "$PY" ]] || PY=python3
TS=$(date '+%F %T')
fails=()
for p in /api/health /health/live /health/ready /metrics; do
  code=$(curl -s -o /tmp/aiops-selfcheck.out -w '%{http_code}' --max-time 5 "$BASE$p" || true)
  if [[ "$code" != "200" ]]; then
    msg="FAIL $p HTTP $code"
    echo "[$TS] $msg" >> "$LOG"
    fails+=("$msg")
  fi
done
if [[ "${#fails[@]}" == "0" ]] && ! grep -q '^aiops_db_healthy 1$' /tmp/aiops-selfcheck.out; then
  msg="FAIL /metrics aiops_db_healthy != 1"
  echo "[$TS] $msg" >> "$LOG"
  fails+=("$msg")
fi
rm -f /tmp/aiops-selfcheck.out
if [[ "${#fails[@]}" == "0" ]]; then
  echo "[$TS] ok" >> "$LOG"
  exit 0
fi
"$PY" "$ROOT/scripts/self_check_notify.py" "${fails[@]}" >> "$LOG" 2>&1 || true
exit 1
