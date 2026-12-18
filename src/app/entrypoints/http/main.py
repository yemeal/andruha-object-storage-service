"""Собирает HTTP-приложение Object Storage."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool

from app.core.logging import setup_logging
from app.core.settings import get_settings
from app.core.storage import StorageSettings
from app.domain.storage import StorageError
from app.entrypoints.http.middlewares import RequestIdMiddleware
from app.entrypoints.http.routers.health import router as health_router
from app.entrypoints.http.routers.objects import internal as internal_objects_router
from app.entrypoints.http.routers.objects import router as objects_router
from app.entrypoints.http.routers.objects import storage_error
from app.infrastructure.storage_runtime import StorageRuntime

logger = structlog.get_logger()


async def cleanup_expired(runtime: StorageRuntime, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await run_in_threadpool(runtime.storage.cleanup)
        except StorageError:
            logger.warning("object storage cleanup unavailable")
        try:
            await asyncio.wait_for(
                stop.wait(), runtime.settings.cleanup_interval_seconds
            )
        except TimeoutError:
            continue


async def generate_variants(runtime: StorageRuntime, stop: asyncio.Event) -> None:
    worker = runtime.variants
    delay = 2
    while not stop.is_set():
        worker.wakeup.clear()
        try:
            if await run_in_threadpool(worker.process_one):
                delay = 2
                continue
        except StorageError:
            logger.warning("media generation backend unavailable")
        # В обычном режиме будит finalize. Опрос нужен для восстановления после сбоя.
        if not stop.is_set():
            await asyncio.to_thread(worker.wakeup.wait, delay)
            delay = min(delay * 2, 30)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    storage_settings = StorageSettings.from_env()
    stop = asyncio.Event()
    workers = []
    if storage_settings is not None:
        runtime = await run_in_threadpool(StorageRuntime, storage_settings)
        app.state.storage_runtime = runtime
        workers = [
            asyncio.create_task(cleanup_expired(runtime, stop)),
            asyncio.create_task(generate_variants(runtime, stop)),
        ]
    app.state.ready = True
    logger.info("application started", version=app.version)
    try:
        yield
    finally:
        app.state.ready = False
        if workers:
            stop.set()
            runtime.variants.wakeup.set()
            await asyncio.gather(*workers)
        app.state.storage_runtime = None
        logger.info("application shutting down")


def create_app() -> FastAPI:
    settings = get_settings()
    setup_logging(settings)

    app = FastAPI(
        title="Andruha Messenger / Object Storage Service",
        version=settings.APP_VERSION,
        lifespan=lifespan,
    )
    app.state.ready = False
    app.state.storage_runtime = None
    app.add_middleware(RequestIdMiddleware)
    app.add_exception_handler(StorageError, storage_error)
    app.include_router(health_router)
    app.include_router(objects_router)
    app.include_router(internal_objects_router)
    return app
