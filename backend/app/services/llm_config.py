"""LLM 运行时配置：DB app_settings.llm_config 覆盖环境变量（后台热生效）。"""
import time

import httpx

from app.core.config import settings
from app.services import settings_store

LLM_KEYS = ("enabled", "provider", "base_url", "model", "api_key", "timeout")
_KEY = "llm_config"


def _env_llm() -> dict:
    return {
        "enabled": bool(settings.llm_enabled),
        "provider": settings.llm_provider or "openai_compatible",
        "base_url": settings.llm_base_url or "",
        "model": settings.llm_model or "",
        "api_key": settings.llm_api_key or "",
        "timeout": int(settings.llm_timeout or 20),
    }


def runtime_llm() -> dict:
    """读取生效配置：DB app_settings.llm_config 优先于环境变量。"""
    over = None
    try:
        from app.core.db import SessionLocal
        with SessionLocal() as db:
            over = settings_store.get_value(db, _KEY, None)
    except Exception:
        over = None
    cfg = _env_llm()
    if isinstance(over, dict):
        for k in LLM_KEYS:
            if k not in over or over[k] is None:
                continue
            v = over[k]
            if k == "enabled":
                cfg[k] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
            elif k == "timeout":
                try:
                    cfg[k] = max(3, min(120, int(v)))
                except Exception:
                    pass
            else:
                cfg[k] = str(v)
    return cfg


def is_available() -> bool:
    c = runtime_llm()
    return bool(c.get("enabled")) and bool(c.get("base_url")) and bool(c.get("model"))


def source() -> str:
    try:
        from app.core.db import SessionLocal
        with SessionLocal() as db:
            return "db" if settings_store.get_value(db, _KEY, None) is not None else "env"
    except Exception:
        return "env"


def masked(cfg: dict | None = None, src: str | None = None) -> dict:
    c = cfg or runtime_llm()
    return {
        "enabled": bool(c.get("enabled")),
        "provider": c.get("provider") or "",
        "base_url": c.get("base_url") or "",
        "model": c.get("model") or "",
        "timeout": c.get("timeout") or 20,
        "api_key_set": bool(c.get("api_key")),
        "source": src or source(),
        "ready": bool(c.get("base_url") and c.get("model")),
    }


def save_config(body: dict) -> dict:
    """保存配置：api_key 留空不修改；clear_key=true 清空；其余字段覆盖。"""
    cur = runtime_llm()
    new = dict(cur)
    for k in ("provider", "base_url", "model"):
        if k in body and body[k] is not None:
            new[k] = str(body[k]).strip()
    if "enabled" in body and body["enabled"] is not None:
        v = body["enabled"]
        new["enabled"] = v if isinstance(v, bool) else str(v).lower() in ("1", "true", "yes", "on")
    if "timeout" in body and body["timeout"] not in (None, ""):
        try:
            new["timeout"] = max(3, min(120, int(body["timeout"])))
        except Exception:
            pass
    if body.get("clear_key"):
        new["api_key"] = ""
    elif body.get("api_key"):
        new["api_key"] = str(body["api_key"]).strip()
    from app.core.db import SessionLocal
    with SessionLocal() as db:
        settings_store.set_value(db, _KEY, {k: new.get(k) for k in LLM_KEYS})
    return new


def test_connection(overrides: dict | None = None) -> dict:
    """探测 OpenAI 兼容端点：POST /chat/completions 最小请求。支持传入未保存的表单值。"""
    cfg = runtime_llm()
    if overrides:
        for k in ("provider", "base_url", "model"):
            if overrides.get(k):
                cfg[k] = str(overrides[k]).strip()
        if overrides.get("enabled") is not None:
            cfg["enabled"] = overrides["enabled"] if isinstance(overrides["enabled"], bool) else str(overrides["enabled"]).lower() in ("1", "true", "yes", "on")
        if overrides.get("api_key"):
            cfg["api_key"] = str(overrides["api_key"]).strip()
        if overrides.get("timeout") not in (None, ""):
            try:
                cfg["timeout"] = max(3, min(120, int(overrides["timeout"])))
            except Exception:
                pass
    base = (cfg.get("base_url") or "").rstrip("/")
    model = cfg.get("model") or ""
    if not base or not model:
        return {"ok": False, "error": "缺少 Base URL 或 Model", "latency_ms": 0, "model": model}
    url = base + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = {"model": model, "temperature": 0, "max_tokens": 8,
            "messages": [{"role": "user", "content": "ping"}]}
    t0 = time.time()
    try:
        with httpx.Client(timeout=min(10, int(cfg.get("timeout") or 10))) as client:
            r = client.post(url, json=body, headers=headers)
            r.raise_for_status()
            data = r.json()
        msg = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return {"ok": True, "latency_ms": int((time.time() - t0) * 1000), "model": data.get("model") or model, "reply": msg[:80]}
    except Exception as e:
        return {"ok": False, "error": str(e)[:240], "latency_ms": int((time.time() - t0) * 1000), "model": model}
