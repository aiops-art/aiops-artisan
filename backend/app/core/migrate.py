"""启动时执行 Alembic 迁移到 head（替代 create_all / 手写列补丁）。"""
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config

from app.core.config import settings

BACKEND = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)


def upgrade_head() -> None:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")
