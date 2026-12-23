"""Сборка runtime Object Storage из настроенных адаптеров."""

from datetime import UTC, datetime, timedelta

from app.application.services.banners import ProfileBannerStorage
from app.application.services.storage import ObjectStorage
from app.application.services.variants import VariantWorker
from app.core.storage import StorageSettings
from app.infrastructure.access_tokens import AccessTokenVerifier
from app.infrastructure.media import MediaRenderer
from app.infrastructure.migrations import upgrade_schema
from app.infrastructure.minio import MinioBlobs
from app.infrastructure.postgres import PostgresObjects


class StorageRuntime:
    def __init__(self, settings: StorageSettings) -> None:
        self._repository = PostgresObjects(settings.postgres)
        self._blobs = MinioBlobs(settings)
        self.auth = AccessTokenVerifier(settings)
        self.settings = settings
        if settings.initialize:
            upgrade_schema(settings.postgres)
            if settings.create_bucket:
                self._blobs.initialize()
        self.variants = VariantWorker(
            self._repository, self._blobs, MediaRenderer(), lambda: datetime.now(UTC)
        )
        self.storage = ObjectStorage(
            self._repository,
            self._blobs,
            lambda: datetime.now(UTC),
            upload_ttl=timedelta(seconds=settings.upload_ttl_seconds),
            hourly_limit=settings.uploads_per_hour,
            cleanup_grace=timedelta(seconds=settings.cleanup_grace_seconds),
            download_ttl=timedelta(seconds=settings.download_ttl_seconds),
            variants=self.variants,
        )
        self.banners = ProfileBannerStorage(
            self._repository,
            self._blobs,
            lambda: datetime.now(UTC),
            upload_ttl=timedelta(seconds=settings.upload_ttl_seconds),
            hourly_limit=settings.uploads_per_hour,
            cleanup_grace=timedelta(seconds=settings.cleanup_grace_seconds),
        )

    def ready(self) -> bool:
        return self._repository.ready() and self._blobs.ready()
