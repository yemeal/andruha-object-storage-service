import subprocess
from io import BytesIO
from uuid import uuid7

import pytest
from imageio_ffmpeg import get_ffmpeg_exe
from PIL import Image
from test_storage_minio import content, finalize, put_blob, reserve
from test_storage_minio import http_storage as http_storage
from test_storage_minio import storage_stack as storage_stack

from .test_download import download

pytestmark = pytest.mark.integration


def test_video_covers_use_rotated_frame_and_keep_mp4(
    http_storage, storage_stack, tmp_path
):
    api, token = http_storage
    actor = token(uuid7())
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    ffmpeg = [get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error"]
    subprocess.run(
        [
            *ffmpeg,
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=1280x720:d=0.25",
            "-c:v",
            "mpeg4",
            "clip.mp4",
        ],
        cwd=tmp_path,
        check=True,
    )
    subprocess.run(
        [
            *ffmpeg,
            "-display_rotation:v",
            "90",
            "-i",
            "clip.mp4",
            "-c",
            "copy",
            "rotated.mp4",
        ],
        cwd=tmp_path,
        check=True,
    )
    original = (tmp_path / "rotated.mp4").read_bytes()
    ticket = reserve(api, actor, content(original, "video/mp4"))
    assert put_blob(ticket, original) == 200
    assert finalize(api, actor, ticket).status_code == 200
    object_id = ticket["objectId"]
    for variant, size in (("thumbnail", (180, 320)), ("preview", (540, 960))):
        response = download(api, service, object_id, variant=variant)
        assert response.headers["content-type"] == "image/webp"
        with Image.open(BytesIO(response.content)) as poster:
            assert poster.size == size
            red, green, blue = poster.convert("RGB").getpixel((80, 80))
            assert red > 230 and green < 20 and blue < 20
    assert download(api, service, object_id).content == original
