import yaml
from datetime import datetime
from pathlib import Path

RULES_FILE = Path(__file__).resolve().parents[1] / "rules" / "rca_rules.yaml"

_cache: dict | None = None
_mtime: float = 0.0


def load_rules(force: bool = False) -> dict:
    global _cache, _mtime
    if not RULES_FILE.exists():
        return {"rules": [], "fallback": {}}
    mtime = RULES_FILE.stat().st_mtime
    if _cache is None or force or mtime != _mtime:
        with RULES_FILE.open("r", encoding="utf-8") as f:
            _cache = yaml.safe_load(f) or {}
        _mtime = mtime
    return _cache


def _match_condition(cond: dict, ctx: dict) -> bool:
    field = cond.get("field", "text")
    needles = [str(x).lower() for x in cond.get("contains", [])]
    requires_all = [str(x).lower() for x in cond.get("requires_all", [])]
    haystack = str(ctx.get(field, "")).lower()
    if needs := cond.get("equals"):
        if str(haystack) != str(needs).lower():
            return False
    if needles and not any(n in haystack for n in needles):
        return False
    if requires_all and not all(n in haystack for n in requires_all):
        return False
    return True


def evaluate_rules(ctx: dict) -> tuple[str, int, str, str, str | None]:
    data = load_rules()
    for rule in data.get("rules", []):
        min_count = rule.get("min_alert_count", 0)
        if ctx.get("alert_count", 1) < min_count:
            continue
        any_conds = rule.get("match_any", [])
        all_conds = rule.get("match_all", [])
        if all_conds and not all(_match_condition(c, ctx) for c in all_conds):
            continue
        if any_conds and not any(_match_condition(c, ctx) for c in any_conds):
            continue
        if not any_conds and not all_conds and min_count == 0:
            continue
        return (
            rule["root_cause"],
            int(rule.get("confidence", 60)),
            rule.get("summary", ""),
            rule.get("suggestion", ""),
            rule.get("id"),
        )
    fb = data.get("fallback", {})
    return (
        fb.get("root_cause", "待确认"),
        int(fb.get("confidence", 45)),
        fb.get("summary", ""),
        fb.get("suggestion", ""),
        None,
    )


def rules_info() -> dict:
    data = load_rules()
    return {
        "file": str(RULES_FILE),
        "mtime": datetime.fromtimestamp(_mtime).isoformat(),
        "count": len(data.get("rules", [])),
        "rules": [
            {"id": r.get("id"), "root_cause": r.get("root_cause"), "confidence": r.get("confidence")}
            for r in data.get("rules", [])
        ],
    }
