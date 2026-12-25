"""Config/rule version history: diff, record, list, rollback helpers."""
from __future__ import annotations

import difflib
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.models import ConfigVersion


def _norm(text: str | None) -> str:
    return (text or "").replace("\r\n", "\n")


def make_diff(before: str, after: str, name: str = "config") -> str:
    b = _norm(before).splitlines(keepends=True)
    a = _norm(after).splitlines(keepends=True)
    return "".join(difflib.unified_diff(b, a, fromfile=f"a/{name}", tofile=f"b/{name}"))


def next_version(db: Session, kind: str, resource_id: str = "") -> int:
    cur = (db.query(ConfigVersion.version)
           .filter(ConfigVersion.kind == kind, ConfigVersion.resource_id == str(resource_id))
           .order_by(ConfigVersion.version.desc())
           .first())
    return int(cur[0]) + 1 if cur else 1


def record(db: Session, *, kind: str, resource_id: str = "", action: str, actor: str,
           before_text: str, after_text: str, reason: str = "", ticket: str = "") -> ConfigVersion:
    v = ConfigVersion(
        kind=kind, resource_id=str(resource_id), version=next_version(db, kind, resource_id),
        action=action, actor=actor or "system", reason=(reason or "")[:255], ticket=(ticket or "")[:128],
        before_text=_norm(before_text), after_text=_norm(after_text),
        diff_text=make_diff(before_text, after_text, name=f"{kind}/{resource_id or 'default'}"),
        created_at=datetime.utcnow(),
    )
    db.add(v)
    db.commit()
    db.refresh(v)
    return v


def list_versions(db: Session, kind: str, resource_id: str = "", limit: int = 50) -> list[ConfigVersion]:
    q = db.query(ConfigVersion).filter(ConfigVersion.kind == kind)
    if resource_id:
        q = q.filter(ConfigVersion.resource_id == str(resource_id))
    return q.order_by(ConfigVersion.version.desc(), ConfigVersion.id.desc()).limit(min(max(limit, 1), 200)).all()


def get_version(db: Session, kind: str, version: int, resource_id: str = "") -> ConfigVersion | None:
    q = db.query(ConfigVersion).filter(ConfigVersion.kind == kind, ConfigVersion.version == int(version))
    if resource_id:
        q = q.filter(ConfigVersion.resource_id == str(resource_id))
    return q.order_by(ConfigVersion.id.desc()).first()


def to_dict(v: ConfigVersion, include_text: bool = False) -> dict:
    d = {
        "id": v.id, "kind": v.kind, "resource_id": v.resource_id, "version": v.version,
        "action": v.action, "actor": v.actor, "reason": v.reason, "ticket": v.ticket,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        "diff_text": v.diff_text or "",
    }
    if include_text:
        d["before_text"] = v.before_text or ""
        d["after_text"] = v.after_text or ""
    return d
