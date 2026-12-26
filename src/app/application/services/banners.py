"""Публикация кадрированных баннеров и связанного статичного кадра."""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid7

from app.domain.banners import BannerCrop
from app.domain.storage import (
    ObjectStatus,
    Purpose,
    StorageError,
    StoredObject,
    UploadIntent,
)


@dataclass(frozen=True, slots=True)
class RenderedBanner:
    content: bytes
    poster: bytes


@dataclass(frozen=True, slots=True)
class BannerCropResult:
    object_id: UUID
    poster_id: UUID
    source_object_id: UUID


@dataclass(frozen=True, slots=True)
class BannerReservation:
    source_id: UUID
    crop: BannerCrop
    banner: StoredObject
    poster: StoredObject

    @property
    def result(self) -> BannerCropResult:
        return BannerCropResult(
            self.banner.object_id, self.poster.object_id, self.source_id
        )

    @property
    def ready(self) -> bool:
        return (
            self.banner.status is ObjectStatus.READY
            and self.poster.status is ObjectStatus.READY
        )


class BannerRepository(Protocol):
    def lookup(self, ids: tuple[UUID, ...]) -> dict[UUID, StoredObject]: ...
    def find_banner_crop(
        self, owner: UUID, request: UUID
    ) -> BannerReservation | None: ...
    def reserve_banner_crop(
        self,
        owner: UUID,
        request: UUID,
        candidate: BannerReservation,
        hourly_limit: int,
        cleanup_grace: timedelta,
    ) -> BannerReservation: ...
    def complete_banner_crop(
        self, owner: UUID, request: UUID, now: datetime
    ) -> BannerReservation: ...
    def validate_banner_crop(
        self, owner: UUID, source_id: UUID, object_id: UUID, poster_id: UUID
    ) -> BannerCrop | None: ...


class BannerBlobs(Protocol):
    def render_banner(
        self, stored: StoredObject, crop: BannerCrop
    ) -> RenderedBanner: ...
    def put_banner(self, stored: StoredObject, content: bytes) -> None: ...


class ProfileBannerStorage:
    def __init__(
        self,
        repository: BannerRepository,
        blobs: BannerBlobs,
        clock: Callable[[], datetime],
        *,
        upload_ttl: timedelta,
        hourly_limit: int,
        cleanup_grace: timedelta,
    ) -> None:
        self._repository = repository
        self._blobs = blobs
        self._clock = clock
        self._upload_ttl = upload_ttl
        self._hourly_limit = hourly_limit
        self._cleanup_grace = cleanup_grace

    def crop(
        self, owner: UUID, source_id: UUID, request: UUID, crop: BannerCrop
    ) -> BannerCropResult:
        existing = self._repository.find_banner_crop(owner, request)
        if existing:
            self._require_same(existing, source_id, crop)
            if existing.ready:
                return existing.result
            if (
                existing.banner.upload_expires_at <= self._clock()
                or existing.poster.upload_expires_at <= self._clock()
            ):
                raise StorageError("upload_expired")
        source = self._repository.lookup((source_id,)).get(source_id)
        if (
            source is None
            or source.owner_id != owner
            or source.status is not ObjectStatus.READY
            or source.intent.purpose is not Purpose.PROFILE_BANNER_SOURCE
        ):
            raise StorageError("object_not_found")
        rendered = self._blobs.render_banner(source, crop)
        now = self._clock()

        def candidate(content: bytes) -> StoredObject:
            intent = UploadIntent(
                Purpose.PROFILE_BANNER,
                "image/webp",
                len(content),
                hashlib.sha256(content).digest(),
            )
            return StoredObject(
                uuid7(),
                owner,
                intent,
                ObjectStatus.PENDING,
                now,
                now + self._upload_ttl,
            )

        banner = candidate(rendered.content)
        poster = (
            banner
            if rendered.content == rendered.poster
            else candidate(rendered.poster)
        )
        proposed = BannerReservation(source_id, crop, banner, poster)
        reserved = self._repository.reserve_banner_crop(
            owner, request, proposed, self._hourly_limit, self._cleanup_grace
        )
        self._require_same(reserved, source_id, crop)
        if reserved.ready:
            return reserved.result
        if (
            reserved.banner.intent != proposed.banner.intent
            or reserved.poster.intent != proposed.poster.intent
        ):
            raise StorageError("backend_unavailable")
        if (
            reserved.banner.upload_expires_at <= self._clock()
            or reserved.poster.upload_expires_at <= self._clock()
        ):
            raise StorageError("upload_expired")
        self._blobs.put_banner(reserved.banner, rendered.content)
        if reserved.poster.object_id != reserved.banner.object_id:
            self._blobs.put_banner(reserved.poster, rendered.poster)
        completed = self._repository.complete_banner_crop(owner, request, self._clock())
        if not completed.ready:
            raise StorageError("upload_expired")
        return completed.result

    @staticmethod
    def _require_same(
        reservation: BannerReservation, source_id: UUID, crop: BannerCrop
    ) -> None:
        if reservation.source_id != source_id or reservation.crop != crop:
            raise StorageError("idempotency_conflict")

    def validate(
        self, owner: UUID, source_id: UUID, object_id: UUID, poster_id: UUID
    ) -> BannerCrop:
        crop = self._repository.validate_banner_crop(
            owner, source_id, object_id, poster_id
        )
        if crop is None:
            raise StorageError("object_not_found")
        return crop
