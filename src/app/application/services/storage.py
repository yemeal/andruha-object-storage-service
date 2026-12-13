"""Координирует выдачу билета и переходы состояния объекта."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid7

from app.domain.storage import (
    InvalidObjectContentError,
    ObjectStatus,
    Purpose,
    StorageError,
    StoredObject,
    UploadIntent,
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
        self, object_id: UUID, now: datetime, rejection: str | None
    ) -> StoredObject: ...

    def lookup(self, ids: tuple[UUID, ...]) -> dict[UUID, StoredObject]: ...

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

    def inspect(self, stored: StoredObject) -> None: ...

    def sign_download(self, stored: StoredObject, expires_in: int) -> str: ...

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
    ) -> None:
        self._repository = repository
        self._blobs = blobs
        self._clock = clock
        self._upload_ttl = upload_ttl
        self._hourly_limit = hourly_limit
        self._cleanup_grace = cleanup_grace
        self._download_ttl = download_ttl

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
        if (
            stored.status is ObjectStatus.PENDING
            and stored.upload_expires_at > self._clock()
        ):
            rejection = None
            try:
                self._blobs.inspect(stored)
            except InvalidObjectContentError as error:
                rejection = str(error)
            stored = self._repository.record_inspection(
                object_id, self._clock(), rejection
            )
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
    ) -> tuple[StoredObject, ...]:
        found = self._repository.lookup(ids)
        ordered = tuple(_ready_object(found, object_id, purpose) for object_id in ids)
        if any(stored.owner_id != owner_id for stored in ordered):
            raise StorageError("object_not_found")
        return ordered

    def download(self, object_id: UUID, purpose: Purpose) -> DownloadTicket:
        stored = _ready_object(
            self._repository.lookup((object_id,)), object_id, purpose
        )
        expires_at = self._clock() + self._download_ttl
        url = self._blobs.sign_download(stored, int(self._download_ttl.total_seconds()))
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
