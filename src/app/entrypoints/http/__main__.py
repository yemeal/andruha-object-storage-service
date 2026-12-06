"""Запуск HTTP-сервера в контейнере."""

import uvicorn

from app.core.settings import get_settings


def main() -> None:
    """Запускает Uvicorn на адресе из настроек сервиса."""
    settings = get_settings()
    uvicorn.run(
        "app.entrypoints.http.main:create_app",
        factory=True,
        host=settings.HOST,
        port=settings.PORT,
    )


if __name__ == "__main__":
    main()
