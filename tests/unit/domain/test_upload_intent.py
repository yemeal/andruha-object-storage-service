import base64
import hashlib

import pytest

from app.domain.storage import Purpose, StorageError, UploadIntent

CHECKSUM = "ungWv48Bz+pBQUDeXa4iI7ADYaOWF3qctBD/YfIAFa0="


@pytest.mark.parametrize(
    ("purpose", "media_type", "size"),
    [
        (Purpose.AVATAR, " IMAGE/JPEG ", 1),
        (Purpose.AVATAR, "image/png", 5 * 1024**2),
        (Purpose.AVATAR, "image/webp", 1),
        (Purpose.ATTACHMENT, "application/pdf", 25 * 1024**2),
        (Purpose.ATTACHMENT, "image/gif", 1),
        (Purpose.ATTACHMENT, "video/mp4", 1),
        (Purpose.ATTACHMENT, "audio/mpeg", 1),
        (Purpose.ATTACHMENT, "audio/ogg", 1),
    ],
)
def test_upload_intent_accepts_supported_formats_at_inclusive_limits(
    purpose: Purpose, media_type: str, size: int
) -> None:
    intent = UploadIntent.create(purpose, media_type, size, CHECKSUM)

    assert intent.media_type == media_type.strip().lower()
    assert intent.size_bytes == size
    assert intent.sha256 == hashlib.sha256(b"abc").digest()
    assert intent.sha256_base64 == CHECKSUM


@pytest.mark.parametrize(
    ("purpose", "size"),
    [
        (Purpose.ATTACHMENT, -1),
        (Purpose.ATTACHMENT, 0),
        (Purpose.ATTACHMENT, 25 * 1024**2 + 1),
        (Purpose.AVATAR, 5 * 1024**2 + 1),
    ],
)
def test_upload_intent_rejects_out_of_range_sizes(purpose: Purpose, size: int) -> None:
    with pytest.raises(StorageError, match=r"^size_out_of_range$"):
        UploadIntent.create(purpose, "image/png", size, CHECKSUM)


@pytest.mark.parametrize(
    ("purpose", "media_type"),
    [
        (Purpose.ATTACHMENT, "application/octet-stream"),
        (Purpose.ATTACHMENT, "image/svg+xml"),
        (Purpose.ATTACHMENT, "image/png; charset=utf-8"),
        (Purpose.AVATAR, "image/gif"),
        (Purpose.AVATAR, "video/mp4"),
    ],
)
def test_upload_intent_enforces_the_purpose_allowlist(
    purpose: Purpose, media_type: str
) -> None:
    with pytest.raises(StorageError, match=r"^media_type_not_allowed$"):
        UploadIntent.create(purpose, media_type, 1, CHECKSUM)


@pytest.mark.parametrize(
    "checksum",
    [
        pytest.param(CHECKSUM.removesuffix("="), id="unpadded"),
        pytest.param(CHECKSUM.replace("+", "-").replace("/", "_"), id="base64url"),
        pytest.param(base64.b64encode(bytes(31)).decode(), id="short-digest"),
        pytest.param(base64.b64encode(bytes(33)).decode(), id="long-digest"),
        pytest.param(CHECKSUM[:-2] + "1=", id="noncanonical-padding-bits"),
    ],
)
def test_upload_intent_requires_canonical_base64_sha256(checksum: str) -> None:
    with pytest.raises(StorageError, match=r"^invalid_checksum$"):
        UploadIntent.create(Purpose.ATTACHMENT, "application/pdf", 1, checksum)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("", id="empty"),
        pytest.param(" . . ", id="dots-and-spaces"),
        pytest.param("photos/frame.png", id="path"),
        pytest.param("photos\\frame.png", id="windows-path"),
        pytest.param("frame\n.png", id="control"),
        pytest.param("frame\u0085.png", id="c1-control"),
        pytest.param("frame\u202e.png", id="bidi-override"),
        pytest.param("frame\u2066.png", id="bidi-isolate"),
        pytest.param("ф" * 256, id="too-long"),
    ],
)
def test_attachment_name_must_be_a_safe_basename(name: str) -> None:
    with pytest.raises(StorageError, match=r"^invalid_file_name$"):
        UploadIntent.create(
            Purpose.ATTACHMENT, "image/png", 1, CHECKSUM, file_name=name
        )


def test_original_attachment_preserves_a_255_character_unicode_name() -> None:
    name = "ё" * 250 + "📸.PNG"

    intent = UploadIntent.create(
        Purpose.ATTACHMENT,
        "image/png",
        1,
        CHECKSUM,
        file_name=name,
        as_file=True,
    )

    assert (intent.file_name, intent.as_file) == (name, True)


@pytest.mark.parametrize(("name", "as_file"), [("avatar.png", False), (None, True)])
def test_avatar_rejects_attachment_display_options(
    name: str | None, as_file: bool
) -> None:
    with pytest.raises(StorageError, match=r"^invalid_attachment_options$"):
        UploadIntent.create(
            Purpose.AVATAR, "image/png", 1, CHECKSUM, file_name=name, as_file=as_file
        )
