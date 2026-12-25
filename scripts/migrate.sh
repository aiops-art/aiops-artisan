#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
PY="$ROOT/backend/.venv/bin/python"
[[ -x "$PY" ]] || PY=python3
if [[ -z "${DATABASE_URL:-}" && -f "$ROOT/.env" ]]; then
  export DATABASE_URL="$(python3 -c "import re; m=re.search(r'^DATABASE_URL=(.*)$', open('$ROOT/.env').read(), re.M); print(m.group(1).strip() if m else '')")"
fi
CMD="${1:-upgrade}"
shift || true
"$PY" -m alembic "$CMD" "$@"
