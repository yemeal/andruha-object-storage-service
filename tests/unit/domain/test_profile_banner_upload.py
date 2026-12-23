import pytest

from app.domain.storage import Purpose, StorageError, UploadIntent

CHECKSUM = "ungWv48Bz+pBQUDeXa4iI7ADYaOWF3qctBD/YfIAFa0="


def test_banner_source_accepts_animated_gif_but_result_is_not_uploadable() -> None:
    source = UploadIntent.create(
        Purpose("profile_banner_source"), "image/gif", 1024, CHECKSUM
    )

    assert source.media_type == "image/gif"
    assert not source.needs_variants
    with pytest.raises(StorageError, match=r"^media_type_not_allowed$"):
        UploadIntent.create(Purpose("profile_banner"), "image/webp", 1024, CHECKSUM)
