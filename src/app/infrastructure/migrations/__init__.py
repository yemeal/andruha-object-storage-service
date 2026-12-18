"""Запуск миграций PostgreSQL из установленного сервиса."""

from pathlib import Path

from alembic import command
from alembic.config import Config

from app.core.storage import PostgresStorageSettings


def upgrade_schema(settings: PostgresStorageSettings) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parent))
    config.attributes["storage_postgres"] = settings
    command.upgrade(config, "head")
