"""Подготовка представлений из одной проверенной копии оригинала."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Event, Lock
from typing import Protocol
from uuid import UUID

from app.domain.storage import MIB, StorageError, StoredObject, Variant

MAX_ATTEMPTS = 3
LEASE = timedelta(minutes=2)
MAX_STAGED_BYTES = 48 * MIB


@dataclass(frozen=True, slots=True)
class VariantJob:
    stored: StoredObject
    attempt: int


@dataclass(frozen=True, slots=True)
class PreparedVariants:
    """Готовые обложки, полученные при финализации из проверенного оригинала."""

    micro_preview: bytes | None
    contents: dict[Variant, bytes]

    @property
    def size_bytes(self) -> int:
        return len(self.micro_preview or b"") + sum(map(len, self.contents.values()))


class VariantRepository(Protocol):
    def claim_variant(self, now: datetime, lease: timedelta) -> VariantJob | None: ...

    def publish_variant(self, job: VariantJob, variant: Variant) -> None: ...

    def fail_variant(self, job: VariantJob, retry_at: datetime | None) -> None: ...


class VariantBlobs(Protocol):
    def read_original(self, stored: StoredObject) -> bytes: ...

    def put_variant(
        self, stored: StoredObject, variant: Variant, content: bytes
    ) -> None: ...


class MediaRenderer(Protocol):
    def render(
        self, original: bytes, media_type: str, missing: tuple[Variant, ...]
    ) -> dict[Variant, bytes]: ...


class VariantWorker:
    def __init__(
        self,
        repository: VariantRepository,
        blobs: VariantBlobs,
        renderer: MediaRenderer,
        clock: Callable[[], datetime],
    ) -> None:
        self._repository = repository
        self._blobs = blobs
        self._renderer = renderer
        self._clock = clock
        self._lock = Lock()
        self._sources: dict[UUID, bytes | PreparedVariants] = {}
        self.wakeup = Event()

    def notify(
        self, object_id: UUID, source: bytes | PreparedVariants | None = None
    ) -> None:
        self.stage(object_id, source)
        self.wakeup.set()

    def stage(self, object_id: UUID, source: bytes | PreparedVariants | None) -> None:
        # Только оптимизация чтения. После перезапуска задание восстановится из БД.
        if source is not None:
            size = _size(source)
            with self._lock:
                self._sources.pop(object_id, None)
                while len(self._sources) >= 64 or (
                    self._sources
                    and sum(map(_size, self._sources.values())) + size
                    > MAX_STAGED_BYTES
                ):
                    self._sources.pop(next(iter(self._sources)))
                if size <= MAX_STAGED_BYTES:
                    self._sources[object_id] = source

    def process_one(self) -> bool:
        job = self._repository.claim_variant(self._clock(), LEASE)
        if job is None:
            return False
        stored = job.stored
        with self._lock:
            source = self._sources.pop(stored.object_id, None)
        if job.attempt > MAX_ATTEMPTS or stored.variants is None:
            self._repository.fail_variant(job, None)
            return True
        try:
            if isinstance(source, PreparedVariants):
                outputs = source.contents
            else:
                if source is None:
                    source = self._blobs.read_original(stored)
                outputs = self._renderer.render(
                    source, stored.intent.media_type, stored.variants.missing
                )
            for variant in stored.variants.missing:
                self._blobs.put_variant(stored, variant, outputs[variant])
                self._repository.publish_variant(job, variant)
        except StorageError as error:
            retry_at = None
            if str(error) == "backend_unavailable" and job.attempt < MAX_ATTEMPTS:
                retry_at = self._clock() + timedelta(seconds=2**job.attempt)
            self._repository.fail_variant(job, retry_at)
        return True


def _size(source: bytes | PreparedVariants) -> int:
    return source.size_bytes if isinstance(source, PreparedVariants) else len(source)
