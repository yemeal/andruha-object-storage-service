<div align="center">

# Andruha Object Storage Service

**Загрузка, выдача и метаданные медиа в Andruha Messenger.**

![Python 3.14](https://img.shields.io/badge/Python_3.14-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)

</div>

---

## Назначение

Сервис хранит в PostgreSQL владельца, назначение и состояние объекта. Клиент загружает и скачивает байты напрямую из приватного MinIO по подписанным ссылкам. Messages проверяет права пользователя на сообщение и аватар, а Object Storage проверяет готовность объекта и его назначение.

`POST /api/v1/objects/uploads` выдаёт подписанный `PUT` после проверки токена Identity и параметров файла. `POST /api/v1/objects/{objectId}/finalize` сверяет размер, SHA‑256 и тип содержимого. Финализация аватара дополнительно декодирует изображение. Оба запроса требуют `Idempotency-Key`. Повтор финализации готового объекта возвращает сохранённый результат из PostgreSQL. Условие `If-None-Match: *` в подписи PUT запрещает заменить уже загруженный объект.

## Представления вложений

Для фотографий JPEG, PNG, WebP, GIF и видео MP4 с `purpose=message_attachment` и `asFile=false` сервис сохраняет две статические копии WebP. Миниатюра `thumbnail` ограничена 320 пикселями по длинной стороне, `preview` — 960. Копии сохраняют пропорции без увеличения, учитывают ориентацию и прозрачность. Для видео и анимированных изображений используется первый кадр. Исходный файл, его имя, контрольная сумма и идентификатор остаются прежними.

После проверки файла сервис пытается за одно декодирование подготовить обе копии и микропревью WebP до 32 пикселей и 512 байт. Микропревью сохраняется в `stored_objects` при переходе в `ready` (миграция `0004_micro_preview`) и передаётся в `finalize` и `validate-use` в опциональном поле `microPreview` (base64). Для старых объектов, файлов с `asFile` и необработанных медиа поле может отсутствовать.

Статус `ready` и задание `media_variants` сохраняются атомарно. Один фоновый обработчик на процесс читает задания из PostgreSQL с блокировкой `SKIP LOCKED`. Он использует уже подготовленные копии или проверенные байты, если они ещё доступны в этом процессе. Буфер ограничен 48 МиБ и 64 объектами. При промахе, в том числе после перезапуска, обработчик снова читает и проверяет оригинал. При таймауте подготовки финализация сохраняет доступность исходного файла и передаёт генерацию копий фоновому обработчику. Задание можно забрать повторно через две минуты. При временной недоступности хранилища предусмотрено до трёх попыток.

Ключ каждой копии имеет вид `message_attachment/{objectId}/v1/{320|960}.webp`. Условная запись исключает замену уже созданного файла при повторе. Готовность каждой копии фиксируется отдельно после PUT. Производные файлы создаются только для готовых объектов, поэтому очистка просроченных загрузок их не затрагивает. При удалении объекта с представлениями адаптер удаляет и его копии.

Внутренний запрос Messages `POST /internal/v1/objects/{objectId}/download-ticket` принимает `purpose` и необязательный `variant`. При отсутствии параметра или значении `original` возвращает билет оригинала. Для `thumbnail` и `preview` подписывает только запрошенную копию. Разрешённый запрос копии старого вложения ставит его в очередь без обхода бакета. Пока копия не готова, сервис отвечает HTTP 409 с кодом `storage.variant_pending` и `Retry-After: 1`. При невозможности декодирования, исчерпании попыток или неподдерживаемом типе отвечает HTTP 422 с кодом `storage.variant_unavailable`. Возможность скачать оригинал сохраняется.

Для декодирования используются Pillow и FFmpeg из колеса `imageio-ffmpeg`. Каждый процесс ограничен 12 секундами, кадр — 32 млн пикселей. Сервис не передаёт дочерним процессам токены и ключи S3. Для Linux-сборки нужен пакет со встроенным исполняемым файлом FFmpeg.

## Локальная разработка

Нужны Python 3.14 и `uv`. Выполните из корня сервиса.

```powershell
uv sync --frozen
uv run --frozen uvicorn --factory app.entrypoints.http.main:create_app --app-dir src --host 127.0.0.1 --port 8005 --reload
```

Проверьте `GET http://127.0.0.1:8005/health/live` и `GET http://127.0.0.1:8005/health/ready`. С `OBJECT_STORAGE_ENABLED=true` готовность зависит от схемы PostgreSQL и доступности бакета MinIO.

Настройки по умолчанию запускают HTTP для проверок. Для медиа используйте Compose либо настройте PostgreSQL, внутренний адрес MinIO, клиентский `OBJECT_STORAGE_PUBLIC_URL`, приватный бакет, ключи Identity и межсервисный токен. При запуске с `OBJECT_STORAGE_INITIALIZE=true` сервис применяет миграции Alembic до `head` и создаёт бакет для локальной разработки.

Для запуска в контейнере выполните `docker compose up -d --build --wait object-storage-service` из корня Andruha после [подготовки общего окружения](https://github.com/yemeal/andruha-messenger/blob/main/docs/local-development.md). В Compose сервис доступен остальным контейнерам на порту `8005`.

### Миграции PostgreSQL

Чтобы применить миграции отдельно, задайте параметры подключения `OBJECT_STORAGE_POSTGRES_*` и выполните из корня сервиса.

```powershell
uv run --locked alembic -c pyproject.toml upgrade head
```

Alembic хранит применённую ревизию в `alembic_version`. Начальная ревизия `0001_stored_objects` также регистрирует уже созданные таблицы M5 с сохранением данных.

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

Изолированный сценарий M5 в родительском репозитории проверяет подписанные PUT и GET на реальном MinIO, повтор финализации, метаданные и очистку незавершённых объектов. Готовые объекты сохраняются при очистке. [Сквозной прогон M5](https://github.com/yemeal/andruha-messenger/blob/main/scripts/e2e/README.md#проверка-m5-на-minio)

## Документация

- [Документация Andruha](https://github.com/yemeal/andruha-messenger/tree/main/docs)
- [Межсервисные контракты](https://github.com/yemeal/andruha-messenger/tree/main/contracts)
- [Настройки сервиса](src/app/core/settings.py)
