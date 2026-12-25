"""运行时本地密钥：未显式配置 SESSION_SECRET / RISK_APPROVAL_SECRET 时自动生成本地随机密钥（替代硬编码默认值）。

存放于 backend/.runtime_secrets.json（0600），首次启动生成；注意：多实例部署必须显式配置同一密钥。
"""
import json
import os
import secrets
from pathlib import Path

_FILE = Path(__file__).resolve().parents[2] / ".runtime_secrets.json"
_CACHE: dict[str, str] = {}


def _load() -> dict:
    if _CACHE:
        return _CACHE
    try:
        if _FILE.exists():
            _CACHE.update(json.loads(_FILE.read_text(encoding="utf-8")))
    except Exception:
        pass
    return _CACHE


def get_secret(name: str) -> str:
    data = _load()
    if name in data and data[name]:
        return data[name]
    val = secrets.token_urlsafe(48)
    data[name] = val
    try:
        _FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(_FILE, 0o600)
        except Exception:
            pass
    except Exception:
        pass  # 磁盘不可写时仍使用进程内随机值
    return val
