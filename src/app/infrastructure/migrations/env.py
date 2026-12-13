"""Соединение и блокировка на время миграции Object Storage."""

from alembic import context
from sqlalchemy import URL, create_engine, text
from sqlalchemy.pool import NullPool

from app.core.storage import PostgresStorageSettings


def migrate_online() -> None:
    settings = context.config.attributes.get("storage_postgres")
    if not isinstance(settings, PostgresStorageSettings):
        settings = PostgresStorageSettings.from_env()
    database_url = URL.create(
        "postgresql+psycopg",
        username=settings.user,
        password=settings.password,
        host=settings.host,
        port=settings.port,
        database=settings.database,
    )
    engine = create_engine(
        database_url, poolclass=NullPool, connect_args={"connect_timeout": 3}
    )
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "SELECT pg_advisory_xact_lock(hashtext('andruha-object-storage-schema'))"
                )
            )
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    context.configure(dialect_name="postgresql", literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    migrate_online()
