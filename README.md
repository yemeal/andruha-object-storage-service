<div align="center">

# Andruha Object Storage Service

**Загрузка, выдача и метаданные медиа в Andruha Messenger.**

![Python 3.14](https://img.shields.io/badge/Python_3.14-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)

</div>

---

## Назначение

Сервис предназначен для хранения метаданных файлов и управления доступом к загрузке и выдаче медиа. Потребители будут ссылаться на медиа по идентификатору объекта.

Сейчас доступна HTTP-основа с проверками состояния, идентификаторами запросов и журналированием. API загрузки и выдачи, схема метаданных и адаптер S3/MinIO запланированы.

## Локальная разработка

Нужны Python 3.14 и `uv`. Выполните из корня сервиса.

```powershell
uv sync --frozen
uv run --frozen uvicorn --factory app.entrypoints.http.main:create_app --app-dir src --host 127.0.0.1 --port 8005 --reload
```

Проверьте `GET http://127.0.0.1:8005/health/live` и `GET http://127.0.0.1:8005/health/ready`. Готовность подтверждает инициализацию HTTP-приложения.

Для запуска достаточно настроек по умолчанию. При необходимости передайте переменные окружения или загрузите `.env` через `uv run --env-file .env`. Адрес HTTP задаётся аргументами `--host` и `--port`. Пример параметров приведён в [`.env.example`](.env.example).

Для запуска в контейнере выполните `docker compose up -d --build --wait object-storage-service` из корня Andruha после [подготовки общего окружения](https://github.com/yemeal/andruha-messenger/blob/main/docs/local-development.md). В Compose сервис доступен остальным контейнерам на порту `8005`.

### Контейнер отдельно

```powershell
docker buildx bake -f compose.build.yml --load --set object-storage-service.tags=andruha/object-storage-service:local object-storage-service
docker run --rm -p 127.0.0.1:8005:8005 andruha/object-storage-service:local
```

Контейнер читает `HOST` и `PORT` из окружения. Если меняете `PORT`, поменяйте и внутренний порт в `-p`.

## Проверки

Из корня сервиса выполните unit-тесты, проверку запуска HTTP и проверки качества.

```powershell
uv run --frozen pytest tests/unit -q
uv run --frozen pytest tests/integration -q
uv run --frozen prek run --all-files
```

HTTP-интеграции проверяют запуск приложения и обработку запросов. Сборка контейнера, порог покрытия и проверки качества определены в [CI](.github/workflows/ci.yml).

## Документация

- [Документация Andruha](https://github.com/yemeal/andruha-messenger/tree/main/docs)
- [Межсервисные контракты](https://github.com/yemeal/andruha-messenger/tree/main/contracts)
- [Настройки сервиса](src/app/core/settings.py)
