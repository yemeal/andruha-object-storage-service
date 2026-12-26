"""Координирует выдачу билета и переходы состояния объекта."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid7

from app.application.services.variants import PreparedVariants, VariantWorker
from app.domain.storage import (
    InvalidObjectContentError,
    ObjectStatus,
    Purpose,
    StorageError,
    StoredObject,
    UploadIntent,
    Variant,
)

CLEANUP_BATCH_SIZE = 32
CLEANUP_LEASE = timedelta(minutes=2)


class ObjectRepository(Protocol):
    def reserve(
        self,
        candidate: StoredObject,
        request_id: UUID,
        hourly_limit: int,
        cleanup_grace: timedelta,
    ) -> StoredObject: ...

    def begin_finalization(
        self, owner_id: UUID, object_id: UUID, request_id: UUID
    ) -> StoredObject: ...

    def record_inspection(
        self,
        object_id: UUID,
        now: datetime,
        rejection: str | None,
        *,
        micro_preview: bytes | None = None,
    ) -> StoredObject: ...

    def lookup(self, ids: tuple[UUID, ...]) -> dict[UUID, StoredObject]: ...

    def retain_attachments(
        self, owner_id: UUID, ids: tuple[UUID, ...], client_message_id: UUID | None
    ) -> dict[UUID, StoredObject]: ...

    def release_attachments(
        self,
        owner_id: UUID,
        ids: tuple[UUID, ...],
        client_message_id: UUID,
        now: datetime,
    ) -> None: ...

    def enqueue_variant(self, object_id: UUID, now: datetime) -> None: ...

    def claim_cleanup(
        self, now: datetime, batch_size: int, lease: timedelta
    ) -> tuple[StoredObject, ...]: ...

    def complete_cleanup(self, object_id: UUID) -> None: ...


@dataclass(frozen=True, slots=True)
class SignedUpload:
    url: str
    headers: dict[str, str]


class ObjectBlobs(Protocol):
    def sign_upload(self, stored: StoredObject, expires_in: int) -> SignedUpload: ...

    def inspect(self, stored: StoredObject) -> bytes | PreparedVariants | None: ...

    def sign_download(
        self, stored: StoredObject, expires_in: int, variant: Variant
    ) -> str: ...

    def delete(self, stored: StoredObject) -> None: ...


@dataclass(frozen=True, slots=True)
class UploadTicket:
    object: StoredObject
    upload: SignedUpload


@dataclass(frozen=True, slots=True)
class DownloadTicket:
    url: str
    expires_at: datetime


class ObjectStorage:
    def __init__(
        self,
        repository: ObjectRepository,
        blobs: ObjectBlobs,
        clock: Callable[[], datetime],
        *,
        upload_ttl: timedelta,
        hourly_limit: int,
        cleanup_grace: timedelta,
        download_ttl: timedelta = timedelta(minutes=5),
        variants: VariantWorker | None = None,
    ) -> None:
        self._repository = repository
        self._blobs = blobs
        self._clock = clock
        self._upload_ttl = upload_ttl
        self._hourly_limit = hourly_limit
        self._cleanup_grace = cleanup_grace
        self._download_ttl = download_ttl
        self._variants = variants

    def create_upload(
        self, owner_id: UUID, request_id: UUID, intent: UploadIntent
    ) -> UploadTicket:
        now = self._clock()
        candidate = StoredObject(
            uuid7(),
            owner_id,
            intent,
            ObjectStatus.PENDING,
            now,
            now + self._upload_ttl,
        )
        stored = self._repository.reserve(
            candidate,
            request_id,
            self._hourly_limit,
            self._cleanup_grace,
        )
        if stored.intent != intent:
            raise StorageError("idempotency_conflict")
        seconds = int((stored.upload_expires_at - self._clock()).total_seconds())
        if seconds < 1:
            raise StorageError("upload_expired")
        if stored.status not in {ObjectStatus.PENDING, ObjectStatus.READY}:
            raise StorageError("object_not_pending")
        return UploadTicket(stored, self._blobs.sign_upload(stored, seconds))

    def finalize(
        self, owner_id: UUID, object_id: UUID, request_id: UUID
    ) -> StoredObject:
        stored = self._repository.begin_finalization(owner_id, object_id, request_id)
        if stored.intent.purpose is Purpose.PROFILE_BANNER:
            raise StorageError("object_not_found")
        if (
            stored.status is ObjectStatus.PENDING
            and stored.upload_expires_at > self._clock()
        ):
            rejection = None
            source = None
            try:
                source = self._blobs.inspect(stored)
            except InvalidObjectContentError as error:
                rejection = str(error)
            if self._variants is not None and source is not None:
                # Worker может забрать задание сразу после commit. Сначала
                # оставляем комплект в ограниченном буфере, затем публикуем ready.
                self._variants.stage(object_id, source)
            if isinstance(source, PreparedVariants) and source.micro_preview:
                stored = self._repository.record_inspection(
                    object_id,
                    self._clock(),
                    rejection,
                    micro_preview=source.micro_preview,
                )
            else:
                stored = self._repository.record_inspection(
                    object_id, self._clock(), rejection
                )
            if (
                self._variants is not None
                and stored.status is ObjectStatus.READY
                and stored.intent.needs_variants
            ):
                self._variants.notify(object_id)
        if stored.status is ObjectStatus.READY:
            return stored
        if stored.rejection is not None:
            raise StorageError(stored.rejection)
        raise StorageError("upload_expired")

    def validate_use(
        self,
        owner_id: UUID,
        purpose: Purpose,
        ids: tuple[UUID, ...],
        client_message_id: UUID | None = None,
    ) -> tuple[StoredObject, ...]:
        if purpose is Purpose.ATTACHMENT:
            found = self._repository.retain_attachments(
                owner_id, ids, client_message_id
            )
        else:
            found = self._repository.lookup(ids)
        ordered = tuple(_ready_object(found, object_id, purpose) for object_id in ids)
        if any(stored.owner_id != owner_id for stored in ordered):
            raise StorageError("object_not_found")
        return ordered

    def release_use(
        self, owner_id: UUID, ids: tuple[UUID, ...], client_message_id: UUID
    ) -> None:
        """Освобождает вложения подтверждённого удаления сообщения для всех."""
        self._repository.release_attachments(
            owner_id, ids, client_message_id, self._clock()
        )

    def download(
        self, object_id: UUID, purpose: Purpose, variant: Variant = Variant.ORIGINAL
    ) -> DownloadTicket:
        stored = _ready_object(
            self._repository.lookup((object_id,)), object_id, purpose
        )
        if variant is not Variant.ORIGINAL:
            if not stored.intent.needs_variants:
                raise StorageError("variant_unavailable")
            if stored.variants is None:
                self._repository.enqueue_variant(object_id, self._clock())
                if self._variants is not None:
                    self._variants.notify(object_id)
                raise StorageError("variant_pending")
            stored.variants.require_ready(variant)
        expires_at = self._clock() + self._download_ttl
        url = self._blobs.sign_download(
            stored, int(self._download_ttl.total_seconds()), variant
        )
        return DownloadTicket(url, expires_at)

    def cleanup(self) -> None:
        batch = self._repository.claim_cleanup(
            self._clock(), CLEANUP_BATCH_SIZE, CLEANUP_LEASE
        )
        for stored in batch:
            self._blobs.delete(stored)
            self._repository.complete_cleanup(stored.object_id)


def _ready_object(
    found: dict[UUID, StoredObject], object_id: UUID, purpose: Purpose
) -> StoredObject:
    stored = found.get(object_id)
    if (
        stored is None
        or stored.status is not ObjectStatus.READY
        or stored.intent.purpose is not purpose
    ):
        raise StorageError("object_not_found")
    return stored
