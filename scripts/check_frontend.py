#!/usr/bin/env python3
"""前端静态一致性检查：app.js 里 $('id') 引用的 DOM id 必须存在（index.html 或 app.js 模板里）。

用法：python3 scripts/check_frontend.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "frontend"
html = (FRONT / "index.html").read_text(encoding="utf-8")
js = (FRONT / "app.js").read_text(encoding="utf-8")

# 定义过的 id：index.html 的静态 id + app.js 模板字符串里的 id="..."
defined = set(re.findall(r'id="([A-Za-z0-9_-]+)"', html)) | set(re.findall(r'id="([A-Za-z0-9_-]+)"', js))
# 引用过的 id：$('xxx')
used = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", js))

missing = sorted(used - defined)
unused = sorted(defined - used)
print(f"ids defined={len(defined)} used={len(used)} missing={len(missing)} unused={len(unused)}")
if missing:
    print("missing ids:", missing)
if unused:
    print("unused ids:", unused[:40])
if missing:
    sys.exit(1)
print("frontend id check OK")
