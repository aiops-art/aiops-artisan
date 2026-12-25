"""RCA / 抑制规则热编辑：读取、校验、原子保存并热加载，无需重启服务。"""
import os
import shutil
import tempfile
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.security import audit, require_role
from app.core.db import get_db
from app.services import config_version_service as cvs
from app.services.rule_loader import load_rules, rules_info

router = APIRouter(prefix="/api/rules", tags=["rules"])

RULES_DIR = Path(__file__).resolve().parents[1] / "rules"
FILES = {
    "rca": ("rca_rules.yaml", "rules", ("id", "root_cause")),
    "inhibit": ("inhibit_rules.yaml", "inhibit_rules", ("source", "targets")),
}


class RuleFileIn(BaseModel):
    text: str
    reason: str = ""
    ticket: str = ""


class RuleRollbackIn(BaseModel):
    version: int
    reason: str = ""
    ticket: str = ""


def _info(kind: str) -> dict:
    name, key, _ = FILES[kind]
    path = RULES_DIR / name
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    parsed = yaml.safe_load(text) or {}
    return {
        "kind": kind,
        "file": str(path),
        "text": text,
        "count": len(parsed.get(key, []) or []),
        "mtime": path.stat().st_mtime if path.exists() else 0,
    }


@router.get("")
def list_rule_files(_: Session = Depends(get_db)):
    return {"files": [_info(k) for k in FILES], "rca": rules_info()}


@router.get("/{kind}")
def get_rule_file(kind: str, _: Session = Depends(get_db)):
    if kind not in FILES:
        raise HTTPException(status_code=404, detail="unknown rule file")
    return _info(kind)


@router.get("/{kind}/versions", dependencies=[Depends(require_role("operator"))])
def list_rule_versions(kind: str, limit: int = 50, db: Session = Depends(get_db)):
    if kind not in FILES:
        raise HTTPException(status_code=404, detail="unknown rule file")
    name, _, _ = FILES[kind]
    items = cvs.list_versions(db, kind=f"rules.{kind}", resource_id=name, limit=limit)
    return {"items": [cvs.to_dict(v) for v in items]}


@router.post("/{kind}/rollback", dependencies=[Depends(require_role("admin"))])
def rollback_rule_file(kind: str, payload: RuleRollbackIn, db: Session = Depends(get_db)):
    if kind not in FILES:
        raise HTTPException(status_code=404, detail="unknown rule file")
    name, key, required = FILES[kind]
    v = cvs.get_version(db, kind=f"rules.{kind}", version=payload.version, resource_id=name)
    if not v:
        raise HTTPException(status_code=404, detail="version not found")
    target = v.after_text or ""
    # validate target before applying
    try:
        parsed = yaml.safe_load(target)
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"历史版本YAML损坏: {e}")
    if not isinstance(parsed, dict) or not isinstance(parsed.get(key), list):
        raise HTTPException(status_code=400, detail="历史版本内容非法")
    path = RULES_DIR / name
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    if path.exists():
        shutil.copy2(path, str(path) + ".bak")
    fd, tmp = tempfile.mkstemp(prefix=".rules-", suffix=".yaml", dir=str(RULES_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(target); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp, 0o644); os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    if kind == "rca":
        load_rules(force=True)
    cvs.record(db, kind=f"rules.{kind}", resource_id=name, action="rollback", actor="admin",
               before_text=before, after_text=target, reason=payload.reason, ticket=payload.ticket)
    audit("settings.rules.rollback", kind, detail=f"to v{payload.version}",
          before={"len": len(before)}, after={"version": payload.version, "reason": payload.reason}, result="ok")
    return _info(kind)


@router.put("/{kind}", dependencies=[Depends(require_role("admin"))])
def save_rule_file(kind: str, payload: RuleFileIn, db: Session = Depends(get_db)):
    if kind not in FILES:
        raise HTTPException(status_code=404, detail="unknown rule file")
    name, key, required = FILES[kind]
    try:
        parsed = yaml.safe_load(payload.text)
    except yaml.YAMLError as e:
        raise HTTPException(status_code=400, detail=f"YAML 语法错误: {e}")
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="YAML 顶层必须是对象")
    items = parsed.get(key)
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail=f"缺少列表字段: {key}")
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail=f"{key}[{idx}] 必须是对象")
        missing = [f for f in required if f not in item]
        if missing:
            raise HTTPException(status_code=400, detail=f"{key}[{idx}] 缺少字段: {', '.join(missing)}")

    path = RULES_DIR / name
    path.parent.mkdir(parents=True, exist_ok=True)
    before = path.read_text(encoding="utf-8") if path.exists() else ""
    if path.exists():
        shutil.copy2(path, str(path) + ".bak")
    fd, tmp = tempfile.mkstemp(prefix=".rules-", suffix=".yaml", dir=str(RULES_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload.text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

    if kind == "rca":
        load_rules(force=True)
    cvs.record(db, kind=f"rules.{kind}", resource_id=name, action="save", actor="admin",
               before_text=before, after_text=payload.text, reason=payload.reason, ticket=payload.ticket)
    audit("settings.rules.save", kind, detail=f"{len(items)} rules",
          before={"len": len(before)}, after={"len": len(payload.text), "reason": payload.reason, "ticket": payload.ticket}, result="ok")
    return _info(kind)
