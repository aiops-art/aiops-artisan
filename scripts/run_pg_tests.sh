#!/usr/bin/env bash
# PostgreSQL 集成回归（Alembic 建表 + 核心 API）。绝不使用生产库，只接受 aiops_artisan_pgtest。
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
PY="$ROOT/backend/.venv/bin/python"
[[ -x "$PY" ]] || PY=python3

if [[ -n "${PG_TEST_URL:-}" ]]; then
  "$PY" tests/test_pg_integration.py
  exit 0
fi

# 从仓库根 .env 的 DATABASE_URL 派生同实例的测试库
if [[ ! -f "$ROOT/.env" ]]; then
  echo "请设置 PG_TEST_URL=postgresql+psycopg://user:pass@host:5432/aiops_artisan_pgtest，或在 $ROOT/.env 配置 DATABASE_URL" >&2
  exit 1
fi
read -r PG_USER PG_PWD PG_HOST PG_PORT PG_DB < <(python3 - "$ROOT/.env" <<'PYEOF'
import re, sys, urllib.parse
s = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r'^DATABASE_URL=postgresql\+psycopg://([^:]+):([^@]+)@([^:/]+):?(\d*)/(\S+)', s, re.M)
if not m:
    sys.exit("DATABASE_URL 不是 postgresql+psycopg 连接串")
u, p, h, port, db = m.groups()
print(urllib.parse.unquote(u), urllib.parse.unquote(p), h, port or "5432", db)
PYEOF
)
export PGPASSWORD="$PG_PWD"
TEST_DB="aiops_artisan_pgtest"
if ! psql -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$TEST_DB'" | grep -q 1; then
  psql -h "$PG_HOST" -p "$PG_PORT" -U "$PG_USER" -d postgres -c "CREATE DATABASE $TEST_DB" >/dev/null
fi
PG_TEST_URL="postgresql+psycopg://${PG_USER}:${PG_PWD}@${PG_HOST}:${PG_PORT}/${TEST_DB}" "$PY" tests/test_pg_integration.py
