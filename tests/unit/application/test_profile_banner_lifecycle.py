from datetime import UTC, datetime, timedelta
from uuid import uuid7

import pytest

from app.application.services.banners import (
    BannerCropResult,
    ProfileBannerStorage,
    RenderedBanner,
)
from app.domain.banners import BannerCrop
from app.domain.storage import (
    ObjectStatus,
    Purpose,
    StorageError,
    StoredObject,
    UploadIntent,
)


def test_crop_requires_owned_source_and_replays_both_ids() -> None:
    now = datetime(2026, 12, 19, tzinfo=UTC)
    owner_id, source_id, request_id = uuid7(), uuid7(), uuid7()
    source = StoredObject(
        source_id,
        owner_id,
        UploadIntent(Purpose.PROFILE_BANNER_SOURCE, "image/gif", 100, bytes(32)),
        ObjectStatus.READY,
        now,
        now + timedelta(minutes=10),
    )

    class Repo:
        result = None

        def find_banner_crop(self, owner, request):
            return self.result if owner == owner_id and request == request_id else None

        def lookup(self, ids):
            return {source_id: source} if source_id in ids else {}

        def reserve_banner_crop(
            self, owner, request, candidate, hourly_limit, cleanup_grace
        ):
            self.result = candidate
            return candidate

        def complete_banner_crop(self, owner, request, now):
            from dataclasses import replace

            self.result = replace(
                self.result,
                banner=replace(self.result.banner, status=ObjectStatus.READY),
                poster=replace(self.result.poster, status=ObjectStatus.READY),
            )
            return self.result

        def validate_banner_crop(self, owner, source_id, object_id, poster_id):
            if (
                self.result is not None
                and owner == owner_id
                and self.result.result
                == BannerCropResult(object_id, poster_id, source_id)
            ):
                return self.result.crop
            return None

    class Blobs:
        available = True

        def render_banner(self, stored, crop):
            assert self.available
            return RenderedBanner(b"animated", b"poster")

        def put_banner(self, stored, content):
            assert self.available

    blobs = Blobs()
    service = ProfileBannerStorage(
        Repo(),
        blobs,
        lambda: now,
        upload_ttl=timedelta(minutes=10),
        hourly_limit=60,
        cleanup_grace=timedelta(minutes=1),
    )
    crop = BannerCrop(0, 0, 1, 1)

    with pytest.raises(StorageError, match=r"^object_not_found$"):
        service.crop(uuid7(), source_id, request_id, crop)

    result = service.crop(owner_id, source_id, request_id, crop)
    assert result.object_id != result.poster_id
    assert result.source_object_id == source_id
    blobs.available = False
    assert service.crop(owner_id, source_id, request_id, crop) == result
    service.validate(owner_id, source_id, result.object_id, result.poster_id)
    with pytest.raises(StorageError, match=r"^object_not_found$"):
        service.validate(owner_id, source_id, result.object_id, uuid7())
    with pytest.raises(StorageError, match=r"^idempotency_conflict$"):
        service.crop(owner_id, source_id, request_id, BannerCrop(0.1, 0, 0.9, 1))
