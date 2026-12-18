import base64
import subprocess
from io import BytesIO
from uuid import uuid7

import pytest
from imageio_ffmpeg import get_ffmpeg_exe
from PIL import Image
from test_storage_minio import (
    PRIVATE,
    content,
    finalize,
    put_blob,
    request_key,
    reserve,
)
from test_storage_minio import http_storage as http_storage
from test_storage_minio import storage_stack as storage_stack


@pytest.mark.integration
def test_micro_preview_is_available_immediately_and_reused_on_validate_use(
    http_storage, storage_stack
):
    api, token = http_storage
    owner = uuid7()
    actor = token(owner)
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    with (
        Image.effect_noise((1600, 1000), 72).convert("RGB") as photo,
        BytesIO() as data,
    ):
        photo.save(data, format="JPEG")
        original = data.getvalue()
    ticket = reserve(api, actor, content(original, "image/jpeg"))
    assert put_blob(ticket, original) == 200
    request = request_key()
    response = finalize(api, actor, ticket, request)
    assert response.status_code == 200
    descriptor = response.json()
    small = base64.b64decode(descriptor["microPreview"], validate=True)
    assert len(small) <= 512
    with Image.open(BytesIO(small)) as image:
        assert image.format == "WEBP"
        assert max(image.size) <= 32
        assert abs(image.width / image.height - 1.6) < 0.1
    assert finalize(api, actor, ticket, request).json() == descriptor
    validated = api.post(
        PRIVATE + "/validate-use",
        headers=service,
        json={
            "ownerId": str(owner),
            "purpose": "message_attachment",
            "objectIds": [ticket["objectId"]],
        },
    )
    assert validated.status_code == 200
    assert validated.json()[0]["microPreview"] == descriptor["microPreview"]


@pytest.mark.integration
def test_video_has_a_static_inline_micro_preview(http_storage, tmp_path):
    api, token = http_storage
    actor = token(uuid7())
    subprocess.run(
        [
            get_ffmpeg_exe(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=1280x720:d=0.25",
            "-c:v",
            "mpeg4",
            "video.mp4",
        ],
        cwd=tmp_path,
        check=True,
    )
    original = (tmp_path / "video.mp4").read_bytes()
    ticket = reserve(api, actor, content(original, "video/mp4"))
    assert put_blob(ticket, original) == 200
    response = finalize(api, actor, ticket)
    assert response.status_code == 200
    tiny = base64.b64decode(response.json()["microPreview"], validate=True)
    assert len(tiny) <= 512
    with Image.open(BytesIO(tiny)) as poster:
        assert poster.format == "WEBP"
        assert poster.size == (32, 18)
        assert poster.n_frames == 1
        red, green, blue = poster.convert("RGB").getpixel((16, 9))
        assert red > 200 and green < 40 and blue < 40
