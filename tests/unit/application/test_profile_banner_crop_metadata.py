from datetime import UTC, datetime, timedelta
from uuid import uuid7

from app.application.services.banners import ProfileBannerStorage
from app.domain.banners import BannerCrop


def test_validate_returns_geometry_of_confirmed_pair():
    owner, source, banner, poster = (uuid7() for _ in range(4))
    crop = BannerCrop(0.1, 0.2, 0.6, 0.6)

    class Repo:
        def validate_banner_crop(self, owner_id, source_id, banner_id, poster_id):
            if (owner_id, source_id, banner_id, poster_id) == (
                owner,
                source,
                banner,
                poster,
            ):
                return crop
            return None

    service = ProfileBannerStorage(
        Repo(),
        None,
        lambda: datetime(2026, 12, 19, tzinfo=UTC),
        upload_ttl=timedelta(minutes=10),
        hourly_limit=60,
        cleanup_grace=timedelta(minutes=1),
    )

    assert service.validate(owner, source, banner, poster) == crop
