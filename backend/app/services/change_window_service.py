"""变更窗口 / 发布冻结：写操作（自愈、运维指令写类）执行前的窗口校验。"""
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.models import ChangeWindow


def _match(scope: str | None, target: str | None) -> bool:
    scope = (scope or "all").strip().lower()
    if scope in ("all", "*"):
        return True
    if not target:
        return False
    names = {x.strip().lower() for x in scope.split(",") if x.strip()}
    return bool(names) and (target.strip().lower() in names or "*" in names)


def check_write_allowed(db: Session, target: str | None = None, now: datetime | None = None) -> tuple[bool, str]:
    """返回 (允许?, 原因)。freeze 始终拦截命中 scope 的写操作；CHANGE_WINDOW_ENFORCE=true 时要求处于活动 window。"""
    now = now or datetime.utcnow()
    actives = db.query(ChangeWindow).filter(ChangeWindow.start_at <= now, ChangeWindow.end_at >= now).all()
    for w in actives:
        if w.kind == "freeze" and _match(w.scope, target):
            return False, f"发布冻结中：{w.name}（{w.reason or '禁止写操作'}，至 {w.end_at.strftime('%Y-%m-%d %H:%M')} UTC）"
    if settings.change_window_enforce:
        if not any(w.kind == "window" and _match(w.scope, target) for w in actives):
            return False, "当前不在变更窗口内（需处于活动 window 时段）"
    return True, ""


def to_dict(w: ChangeWindow) -> dict:
    return {
        "id": w.id, "name": w.name, "kind": w.kind, "scope": w.scope,
        "start_at": w.start_at.isoformat() if w.start_at else None,
        "end_at": w.end_at.isoformat() if w.end_at else None,
        "reason": w.reason, "created_by": w.created_by,
        "created_at": w.created_at.isoformat() if w.created_at else None,
        "active": bool(w.start_at and w.end_at and w.start_at <= datetime.utcnow() <= w.end_at),
    }
