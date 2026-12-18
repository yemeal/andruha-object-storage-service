from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid7

from app.application.services.storage import ObjectStorage, SignedUpload
from app.domain.storage import ObjectStatus, Purpose, UploadIntent


def test_finalize_replays_ready_metadata_when_blob_storage_is_unavailable() -> None:
    now = datetime(2026, 12, 11, tzinfo=UTC)
    owner, request_id = uuid7(), uuid7()
    intent = UploadIntent.create(
        Purpose.ATTACHMENT,
        "application/pdf",
        18,
        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
    )

    class Objects:
        def reserve(self, candidate, request_id, hourly_limit, cleanup_grace):
            self.stored = candidate
            return self.stored

        def begin_finalization(self, owner_id, object_id, request_id):
            return self.stored

        def record_inspection(self, object_id, now, rejection):
            self.stored = replace(self.stored, status=ObjectStatus.READY)
            return self.stored

    class Blobs:
        available = True

        def sign_upload(self, stored, expires_in):
            return SignedUpload("https://storage.example/upload", {})

        def inspect(self, stored):
            assert self.available

    blobs = Blobs()
    service = ObjectStorage(
        Objects(),
        blobs,
        lambda: now,
        upload_ttl=timedelta(minutes=10),
        hourly_limit=60,
        cleanup_grace=timedelta(minutes=1),
    )
    ticket = service.create_upload(owner, uuid7(), intent)
    confirmed = service.finalize(owner, ticket.object.object_id, request_id)
    blobs.available = False
    replayed = service.finalize(owner, ticket.object.object_id, request_id)

    assert replayed == confirmed
    assert replayed.status is ObjectStatus.READY
    assert replayed.intent == intent
