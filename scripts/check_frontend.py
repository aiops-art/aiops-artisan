#!/usr/bin/env python3
"""前端静态一致性检查：app.js 里 $('id') 引用的 DOM id 必须存在（index.html 或 app.js 模板里）。

同时识别动态布局约定（data-tab / data-view / SVG href）与间接引用（renderMore / querySelectorAll / url(#id)），
避免把有效 id 误报为未使用。
用法：python3 scripts/check_frontend.py
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONT = ROOT / "frontend"
html = (FRONT / "index.html").read_text(encoding="utf-8")
js = (FRONT / "app.js").read_text(encoding="utf-8")
both = html + "\n" + js

defined = set(re.findall(r'id="([A-Za-z0-9_-]+)"', html)) | set(re.findall(r'id="([A-Za-z0-9_-]+)"', js))
used = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", js))
used |= set(re.findall(r"renderMore\('([A-Za-z0-9_-]+)'", js))
used |= set(re.findall(r"getElementById\('([A-Za-z0-9_-]+)'\)", js))
used |= set(re.findall(r"querySelectorAll\('#([A-Za-z0-9_-]+)", js))
used |= set(re.findall(r"url\(#([A-Za-z0-9_-]+)\)", both))
tabs = set(re.findall(r'data-tab="([A-Za-z0-9_-]+)"', html))
used |= {"view-" + x for x in re.findall(r'data-view="([A-Za-z0-9_-]+)"', html)}
used |= set(re.findall(r'href="#([A-Za-z0-9_-]+)"', html))
for prefix, names in {"tab-": {"engine", "integrations", "notify", "traffic", "rules", "audit"},
                      "kb-tab-": {"search", "runbooks"},
                      "rtab-": {"history", "generate"},
                      "qtab-": {"analysis", "rules"}}.items():
    used |= {prefix + x for x in (tabs & names)}
for prefix in ("qtab-", "rtab-", "kb-tab-", "tab-"):
    if prefix in js:
        used |= {x for x in defined if x.startswith(prefix)}

missing = sorted(used - defined)
unused = sorted(defined - used)
print(f"ids defined={len(defined)} used={len(used)} missing={len(missing)} unused={len(unused)}")
if missing:
    print("missing ids:", missing)
if unused:
    print("unused ids:", unused[:60])
if missing:
    sys.exit(1)
print("frontend id check OK")
