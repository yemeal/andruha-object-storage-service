import hashlib
from datetime import timedelta
from io import BytesIO
from uuid import uuid7

import httpx2
import pytest
from PIL import Image
from test_storage_m5_edges import storage_at_fixed_time as storage_at_fixed_time
from test_storage_m5_edges import upload
from test_storage_minio import storage_stack as storage_stack

from app.application.services.variants import VariantWorker
from app.core.storage import StorageSettings
from app.domain.storage import Purpose, StorageError, UploadIntent, Variant
from app.infrastructure.media import MediaRenderer
from app.infrastructure.minio import MinioBlobs

pytestmark = pytest.mark.integration


def test_restart_after_put_recovers_job_and_retries_only_missing_size(
    storage_at_fixed_time,
):
    storage, repository, clock = storage_at_fixed_time
    settings = StorageSettings.from_env()
    assert settings is not None
    blobs = MinioBlobs(settings)
    with Image.new("RGB", (1920, 1080), "blue") as image, BytesIO() as data:
        image.save(data, format="JPEG")
        original = data.getvalue()
    intent = UploadIntent(
        Purpose.ATTACHMENT,
        "image/jpeg",
        len(original),
        hashlib.sha256(original).digest(),
    )
    owner = uuid7()
    ticket = storage.create_upload(owner, uuid7(), intent)
    upload(ticket, original)
    object_id = ticket.object.object_id
    stored = storage.finalize(owner, object_id, uuid7())

    lease = timedelta(seconds=30)
    abandoned = repository.claim_variant(clock(), lease)
    assert abandoned is not None
    assert repository.claim_variant(clock(), lease) is None
    with Image.new("RGB", (320, 180), "blue") as image, BytesIO() as data:
        image.save(data, format="WEBP", lossless=True)
        first_thumbnail = data.getvalue()
    blobs.put_variant(stored, Variant.THUMBNAIL, first_thumbnail)
    with pytest.raises(StorageError, match=r"^variant_pending$"):
        storage.download(object_id, Purpose.ATTACHMENT, Variant.THUMBNAIL)

    class PreviewOutage(MinioBlobs):
        def put_variant(self, stored, variant, content):
            if variant is Variant.PREVIEW:
                raise StorageError("backend_unavailable")
            super().put_variant(stored, variant, content)

    clock.now += lease
    restarted = VariantWorker(
        repository, PreviewOutage(settings), MediaRenderer(), clock
    )
    assert restarted.process_one()
    # Запоздавший первый исполнитель уже не может изменить статус.
    repository.fail_variant(abandoned, None)
    thumb = storage.download(object_id, Purpose.ATTACHMENT, Variant.THUMBNAIL)
    with httpx2.Client(trust_env=False) as client:
        assert client.get(thumb.url).content == first_thumbnail
    with pytest.raises(StorageError, match=r"^variant_pending$"):
        storage.download(object_id, Purpose.ATTACHMENT, Variant.PREVIEW)
    assert not restarted.process_one()

    clock.now += timedelta(seconds=5)
    recovered = VariantWorker(repository, blobs, MediaRenderer(), clock)
    assert recovered.process_one()
    assert not recovered.process_one()
    preview = storage.download(object_id, Purpose.ATTACHMENT, Variant.PREVIEW)
    with (
        httpx2.Client(trust_env=False) as client,
        Image.open(BytesIO(client.get(preview.url).content)) as image,
    ):
        assert image.size == (960, 540)
