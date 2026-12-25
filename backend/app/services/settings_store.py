"""运行时配置存取（DB app_settings 表，JSON 文本值）。"""
import json
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.models import AppSetting


def get_value(db: Session, key: str, default=None):
    row = db.get(AppSetting, key)
    if not row:
        return default
    try:
        return json.loads(row.value)
    except Exception:
        return default


def set_value(db: Session, key: str, value) -> None:
    row = db.get(AppSetting, key)
    raw = json.dumps(value, ensure_ascii=False)
    if row:
        row.value = raw
        row.updated_at = datetime.utcnow()
    else:
        db.add(AppSetting(key=key, value=raw, updated_at=datetime.utcnow()))
    db.commit()
