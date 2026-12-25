"""自愈 M3 外部执行通道：审批通过后投递执行器 + 回调 HMAC-SHA256 验签。"""
import hashlib
import hmac
import json

import httpx

from app.core.config import settings


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify(secret: str, body: bytes, signature: str | None) -> bool:
    if not secret or not signature:
        return False
    return hmac.compare_digest(sign(secret, body), str(signature).strip().lower())


def dispatch_execution(plan_id: int, payload: dict) -> dict:
    """把审批通过的 executable 计划投递给外部执行器（带 X-Signature）。测试可 monkeypatch。"""
    url = (settings.remediation_executor_url or "").strip()
    if not url:
        return {"sent": False, "reason": "REMEDIATION_EXECUTOR_URL not configured"}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if settings.remediation_signing_secret:
        headers["X-Signature"] = sign(settings.remediation_signing_secret, body)
    try:
        with httpx.Client(timeout=8) as client:
            r = client.post(url, content=body, headers=headers)
        ok = 200 <= r.status_code < 300
        return {"sent": ok, "status_code": r.status_code, "response": (r.text or "")[:300]}
    except Exception as e:
        return {"sent": False, "error": str(e)}


def post_signed(url: str, payload: dict) -> dict:
    """通用 HMAC 签名派发（运维指令 etc）：返回 sent / status_code / json / error。"""
    url = (url or "").strip()
    if not url:
        return {"sent": False, "reason": "executor url not configured"}
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if settings.remediation_signing_secret:
        headers["X-Signature"] = sign(settings.remediation_signing_secret, body)
    try:
        with httpx.Client(timeout=10) as client:
            r = client.post(url, content=body, headers=headers)
        ok = 200 <= r.status_code < 300
        data = None
        try:
            data = r.json()
        except Exception:
            pass
        return {"sent": ok, "status_code": r.status_code, "json": data, "response": (r.text or "")[:300]}
    except Exception as e:
        return {"sent": False, "error": str(e)}
