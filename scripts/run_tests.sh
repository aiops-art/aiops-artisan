#!/usr/bin/env bash
# 一键本地回归：12+ 套后端测试 + 前端静态检查 + （可选）前端冒烟
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
for t in tests/test_*.py; do
  echo "== $t"
  python3 "$t" | tail -1
done
cd "$ROOT"
python3 scripts/check_frontend.py | tail -1
if command -v node >/dev/null 2>&1; then
  node --check frontend/app.js && echo "app.js syntax OK"
fi
if [[ "${WITH_SMOKE:-0}" == "1" ]]; then
  CHROME_PATH="${CHROME_PATH:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}" python3 scripts/frontend_smoke.py
fi
echo "all checks passed"
