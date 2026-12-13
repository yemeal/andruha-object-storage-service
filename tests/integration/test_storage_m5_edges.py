import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from io import BytesIO
from threading import Barrier
from uuid import uuid7

import boto3
import httpx2
import pytest
from PIL import Image
from test_storage_minio import PDF
from test_storage_minio import storage_stack as storage_stack

from app.application.services.storage import ObjectStorage, UploadTicket
from app.core.storage import StorageSettings
from app.domain.storage import ObjectStatus, Purpose, StorageError, UploadIntent
from app.infrastructure.migrations import upgrade_schema
from app.infrastructure.minio import MinioBlobs
from app.infrastructure.postgres import PostgresObjects

pytestmark = pytest.mark.integration
LIMIT = 6


@dataclass(slots=True)
class Clock:
    now: datetime

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def storage_at_fixed_time(storage_stack, monkeypatch):
    _, env = storage_stack
    for name in (
        "OBJECT_STORAGE_S3_READ_ACCESS_KEY",
        "OBJECT_STORAGE_S3_READ_SECRET_KEY",
        "OBJECT_STORAGE_S3_REGION",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("JWT_PUBLIC_KEYS", '{"unused": "unused.pem"}')
    settings = StorageSettings.from_env()
    assert settings is not None
    repository = PostgresObjects(settings.postgres)
    blobs = MinioBlobs(settings)
    upgrade_schema(settings.postgres)
    blobs.initialize()
    clock = Clock(datetime(2026, 1, 1, tzinfo=UTC))
    storage = ObjectStorage(
        repository,
        blobs,
        clock,
        upload_ttl=timedelta(minutes=10),
        hourly_limit=LIMIT,
        cleanup_grace=timedelta(),
    )
    return storage, repository, clock


def attachment_intent(data: bytes = PDF) -> UploadIntent:
    return UploadIntent(
        Purpose.ATTACHMENT, "application/pdf", len(data), hashlib.sha256(data).digest()
    )


def upload(ticket: UploadTicket, data: bytes = PDF) -> None:
    with httpx2.Client(trust_env=False) as client:
        result = client.put(
            ticket.upload.url, headers=ticket.upload.headers, content=data
        )
    assert result.status_code == 200


def test_upload_replay_keeps_one_reservation_and_original_expiry(
    storage_at_fixed_time,
) -> None:
    storage, _, clock = storage_at_fixed_time
    owner, request_id = uuid7(), uuid7()
    intent = attachment_intent()
    barrier = Barrier(4, timeout=10)

    def reserve() -> UploadTicket:
        barrier.wait()
        return storage.create_upload(owner, request_id, intent)

    with ThreadPoolExecutor(max_workers=4) as workers:
        reservations = [workers.submit(reserve) for _ in range(4)]
        objects = [future.result(timeout=15).object for future in reservations]
    assert len({obj.object_id for obj in objects}) == 1
    assert len({obj.upload_expires_at for obj in objects}) == 1

    clock.now += timedelta(minutes=9, seconds=30)
    replay = storage.create_upload(owner, request_id, intent).object
    assert replay == objects[0]
    clock.now = replay.upload_expires_at
    with pytest.raises(StorageError, match=r"^upload_expired$"):
        storage.create_upload(owner, request_id, intent)


def test_concurrent_uploads_cannot_overspend_the_last_quota_slot(
    storage_at_fixed_time,
) -> None:
    storage, _, clock = storage_at_fixed_time
    owner = uuid7()
    intent = attachment_intent()
    for _ in range(LIMIT - 1):
        storage.create_upload(owner, uuid7(), intent)
    barrier = Barrier(4, timeout=10)

    def try_reserve(request_id):
        barrier.wait()
        return storage.create_upload(owner, request_id, intent)

    accepted = []
    rejected = []
    request_ids = [uuid7() for _ in range(4)]
    with ThreadPoolExecutor(max_workers=4) as workers:
        attempts = {
            request_id: workers.submit(try_reserve, request_id)
            for request_id in request_ids
        }
        for request_id, attempt in attempts.items():
            try:
                accepted.append((request_id, attempt.result(timeout=15).object))
            except StorageError as error:
                rejected.append(str(error))

    assert rejected == ["upload_limit_reached"] * 3
    [(request_id, original)] = accepted
    assert storage.create_upload(owner, request_id, intent).object == original
    other_owner = storage.create_upload(uuid7(), request_id, intent).object
    assert other_owner.object_id != original.object_id

    clock.now += timedelta(hours=1)
    assert (
        storage.create_upload(owner, uuid7(), intent).object.status
        is ObjectStatus.PENDING
    )


def test_concurrent_finalization_replays_the_same_verified_bytes(
    storage_at_fixed_time,
) -> None:
    storage, _, _ = storage_at_fixed_time
    owner = uuid7()
    ticket = storage.create_upload(owner, uuid7(), attachment_intent())
    object_id = ticket.object.object_id
    request_id = uuid7()
    with pytest.raises(StorageError, match=r"^object_not_uploaded$"):
        storage.finalize(owner, object_id, request_id)
    upload(ticket)
    barrier = Barrier(3, timeout=10)

    def finish(key):
        barrier.wait()
        return storage.finalize(owner, object_id, key)

    with ThreadPoolExecutor(max_workers=3) as workers:
        operations = [
            workers.submit(finish, key) for key in (request_id, request_id, uuid7())
        ]
        verified = [operation.result(timeout=15) for operation in operations]
    assert verified[0].status is ObjectStatus.READY
    assert verified == [verified[0]] * 3
    assert storage.validate_use(owner, Purpose.ATTACHMENT, (object_id,)) == (
        verified[0],
    )

    download = storage.download(object_id, Purpose.ATTACHMENT)
    with httpx2.Client(trust_env=False) as client:
        result = client.get(download.url)
    assert result.status_code == 200
    assert result.content == PDF
    assert result.headers["cache-control"] == "private, no-store"


def test_cleanup_retries_an_abandoned_claim_and_keeps_ready_bytes(
    storage_at_fixed_time,
) -> None:
    storage, repository, clock = storage_at_fixed_time
    clock.now = datetime(2025, 1, 1, tzinfo=UTC)
    owner = uuid7()
    intent = attachment_intent()
    ready = storage.create_upload(owner, uuid7(), intent)
    ready_id = ready.object.object_id
    upload(ready)
    storage.finalize(owner, ready_id, uuid7())

    first = storage.create_upload(owner, uuid7(), intent)
    second = storage.create_upload(owner, uuid7(), intent)
    for ticket in (first, second):
        upload(ticket)
    pending_ids = (first.object.object_id, second.object.object_id)
    clock.now = first.object.upload_expires_at
    for object_id in pending_ids:
        with pytest.raises(StorageError, match=r"^upload_expired$"):
            storage.finalize(owner, object_id, uuid7())

    lease = timedelta(minutes=2)
    [abandoned] = repository.claim_cleanup(clock.now, batch_size=1, lease=lease)
    assert abandoned.object_id in pending_ids
    [unclaimed] = [
        object_id for object_id in pending_ids if object_id != abandoned.object_id
    ]
    storage.cleanup()
    before_retry = repository.lookup((*pending_ids, ready_id))
    assert before_retry[abandoned.object_id].status is ObjectStatus.EXPIRED
    assert before_retry[unclaimed].status is ObjectStatus.DELETED
    assert before_retry[ready_id].status is ObjectStatus.READY

    clock.now += lease
    storage.cleanup()
    after_retry = repository.lookup(pending_ids)
    assert {obj.status for obj in after_retry.values()} == {ObjectStatus.DELETED}
    download = storage.download(ready_id, Purpose.ATTACHMENT)
    with httpx2.Client(trust_env=False) as client:
        result = client.get(download.url)
    assert result.status_code == 200
    assert result.content == PDF


@pytest.mark.parametrize(
    ("image_type", "media_type", "width", "ready"),
    [
        ("PNG", "image/png", 4096, True),
        ("PNG", "image/png", 4097, False),
        ("JPEG", "image/jpeg", 70, True),
        ("WEBP", "image/webp", 70, True),
    ],
)
def test_avatar_finalize_enforces_decoded_dimensions_and_format(
    storage_at_fixed_time, image_type: str, media_type: str, width: int, ready: bool
) -> None:
    storage, _, _ = storage_at_fixed_time
    with Image.new("RGB", (width, 1)) as avatar, BytesIO() as data:
        avatar.save(data, format=image_type)
        contents = data.getvalue()
    owner = uuid7()
    intent = UploadIntent(
        Purpose.AVATAR, media_type, len(contents), hashlib.sha256(contents).digest()
    )
    ticket = storage.create_upload(owner, uuid7(), intent)
    upload(ticket, contents)
    object_id, request_id = ticket.object.object_id, uuid7()

    if ready:
        assert (
            storage.finalize(owner, object_id, request_id).status is ObjectStatus.READY
        )
    else:
        for _ in range(2):
            with pytest.raises(StorageError, match=r"^avatar_dimensions_out_of_range$"):
                storage.finalize(owner, object_id, request_id)
        with pytest.raises(StorageError, match=r"^object_not_found$"):
            storage.download(object_id, Purpose.AVATAR)


@pytest.mark.parametrize(
    ("expected", "stored", "content_type", "error"),
    [
        pytest.param(PDF, PDF + b"x", "application/pdf", "size_mismatch", id="size"),
        pytest.param(PDF, PDF, "image/png", "media_type_mismatch", id="content-type"),
        pytest.param(
            PDF,
            PDF.replace(b"1.4", b"1.7"),
            "application/pdf",
            "checksum_mismatch",
            id="checksum",
        ),
        pytest.param(
            b"plain bytes",
            b"plain bytes",
            "application/pdf",
            "media_type_mismatch",
            id="file-signature",
        ),
    ],
)
def test_finalize_never_makes_inconsistent_stored_content_available(
    storage_at_fixed_time, storage_stack, expected, stored, content_type, error
) -> None:
    storage, _, _ = storage_at_fixed_time
    _, env = storage_stack
    owner = uuid7()
    ticket = storage.create_upload(owner, uuid7(), attachment_intent(expected))
    object_id = ticket.object.object_id

    # Записываем тестовую фикстуру напрямую, чтобы проверить финализацию независимо от PUT.
    with closing(
        boto3.client(
            "s3",
            endpoint_url=env["OBJECT_STORAGE_S3_ENDPOINT"],
            region_name="us-east-1",
            aws_access_key_id=env["OBJECT_STORAGE_S3_ACCESS_KEY"],
            aws_secret_access_key=env["OBJECT_STORAGE_S3_SECRET_KEY"],
        )
    ) as minio:
        minio.put_object(
            Bucket=env["OBJECT_STORAGE_BUCKET"],
            Key=f"message_attachment/{object_id}",
            Body=stored,
            ContentType=content_type,
        )

    request_id = uuid7()
    for _ in range(2):
        with pytest.raises(StorageError) as problem:
            storage.finalize(owner, object_id, request_id)
        assert str(problem.value) == error
    with pytest.raises(StorageError, match=r"^object_not_found$"):
        storage.validate_use(owner, Purpose.ATTACHMENT, (object_id,))
    with pytest.raises(StorageError, match=r"^object_not_found$"):
        storage.download(object_id, Purpose.ATTACHMENT)
