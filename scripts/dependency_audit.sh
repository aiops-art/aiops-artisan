#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/backend"
PY="$ROOT/backend/.venv/bin/python"
[[ -x "$PY" ]] || PY=python3
AUDIT="$ROOT/backend/.venv/bin/pip-audit"
if [[ ! -x "$AUDIT" ]]; then
  echo "pip-audit 未安装：.venv/bin/pip install pip-audit"
  exit 2
fi
OUT="${1:-$ROOT/docs/dependency-audit.json}"
"$AUDIT" --vulnerability-service osv --format json --timeout 30 > "$OUT" 2>/tmp/aiops-pip-audit.err || true
python3 - "$OUT" << 'PY'
import json, sys
d = json.load(open(sys.argv[1]))
vuln = [x for x in d.get("dependencies", []) if x.get("vulns")]
print(f"依赖漏洞扫描：{len(d.get('dependencies', []))} 个包，{len(vuln)} 个存在已知漏洞")
for x in vuln:
    print(f"  {x['name']}=={x['version']}: {', '.join(v['id'] for v in x['vulns'][:6])}")
PY
