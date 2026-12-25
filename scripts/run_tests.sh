#!/usr/bin/env bash
# 一键本地回归：12+ 套后端测试 + 前端静态检查 + （可选）前端冒烟
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
PY="$ROOT/backend/.venv/bin/python"
[[ -x "$PY" ]] || PY=python3
for t in tests/test_*.py; do
  [[ "$t" == "tests/test_pg_integration.py" ]] && continue
  echo "== $t"
  "$PY" "$t" | tail -1
done
cd "$ROOT"
if [[ "${RUN_PG_TESTS:-0}" == "1" ]]; then bash scripts/run_pg_tests.sh; fi
python3 scripts/check_frontend.py | tail -1
if command -v node >/dev/null 2>&1; then
  node --check frontend/app.js && echo "app.js syntax OK"
fi
if [[ "${WITH_SMOKE:-0}" == "1" ]]; then
  CHROME_PATH="${CHROME_PATH:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}" "$PY" scripts/frontend_smoke.py
fi
echo "all checks passed"
