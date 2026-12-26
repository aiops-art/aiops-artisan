import re

import httpx

from app.core.config import settings
from app.services import llm_config


def _strip_think(text: str) -> str:
    """去掉推理模型（deepseek-r1/qwen thinking 等）输出的 <think>...</think> 段。"""
    if not text:
        return ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


SYSTEM_PROMPT = (
    "你是资深 SRE，擅长基于告警与证据链做根因判断和处置建议。"
    "只输出 JSON，字段为 root_cause、summary、recommendation。"
    "不要臆造不存在的指标；证据不足时说明不确定性。"
)


def is_available() -> bool:
    return llm_config.is_available()


def _build_prompt(incident: dict) -> str:
    alerts = incident.get("alerts", [])
    evidences = incident.get("evidences", [])
    lines = [
        f"事件: {incident.get('title')}",
        f"服务: {incident.get('service')} 集群: {incident.get('cluster')} 命名空间: {incident.get('namespace')}",
        f"规则判断: {incident.get('root_cause')} (置信度 {incident.get('confidence')}%)",
        "告警:",
    ]
    for a in alerts[:15]:
        lines.append(f"- {a.get('alertname')} [{a.get('severity')}] {a.get('summary') or a.get('description') or ''}")
    lines.append("证据链:")
    for e in evidences[:20]:
        lines.append(f"- [{e.get('type')}] {e.get('content')}")
    return "\n".join(lines)


def analyze_incident(incident: dict) -> dict:
    if not is_available():
        return {"available": False, "fallback": True, "reason": "LLM disabled"}
    cfg = llm_config.runtime_llm()
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = {
        "model": cfg["model"],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": _build_prompt(incident)},
        ],
    }
    try:
        with httpx.Client(timeout=cfg["timeout"]) as client:
            r = client.post(url, json=body, headers=headers)
            r.raise_for_status()
            text = _strip_think(r.json()["choices"][0]["message"]["content"])
        import json
        parsed = json.loads(text)
        return {"available": True, "fallback": False, "result": parsed}
    except Exception as e:
        return {"available": True, "fallback": True, "reason": str(e)}


def chat_messages(messages: list[dict], max_tokens: int | None = None) -> dict:
    """通用多轮对话补全（OpenAI 兼容），未启用或失败返回 {"ok": False, ...}。"""
    if not is_available():
        return {"ok": False, "fallback": True, "reason": "LLM disabled"}
    cfg = llm_config.runtime_llm()
    url = cfg["base_url"].rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg["api_key"]:
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    body = {
        "model": cfg["model"],
        "temperature": 0.2,
        "messages": messages,
    }
    if max_tokens:
        body["max_tokens"] = int(max_tokens)
    try:
        with httpx.Client(timeout=cfg["timeout"]) as client:
            r = client.post(url, json=body, headers=headers)
            r.raise_for_status()
            text = _strip_think(r.json()["choices"][0]["message"]["content"])
        return {"ok": True, "fallback": False, "text": text}
    except Exception as e:
        return {"ok": False, "fallback": True, "reason": str(e)}


def chat(system_prompt: str, user_prompt: str) -> dict:
    """单轮对话补全（保留旧签名，内部走 chat_messages）。"""
    return chat_messages([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ])
