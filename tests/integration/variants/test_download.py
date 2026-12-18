import time
from io import BytesIO
from uuid import uuid7

import httpx2
import psycopg
import pytest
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

pytestmark = pytest.mark.integration


def download(api, service, object_id, **options):
    deadline = time.monotonic() + 15
    while True:
        ticket = api.post(
            f"{PRIVATE}/{object_id}/download-ticket",
            headers=service,
            json={"purpose": "message_attachment", **options},
        )
        if ticket.status_code != 409:
            break
        assert ticket.json() == {"code": "storage.variant_pending"}
        assert ticket.headers["Retry-After"] == "1"
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert ticket.status_code == 200
    with httpx2.Client(trust_env=False) as client:
        response = client.get(ticket.json()["url"])
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    return response


def test_jpeg_downloads_both_sizes_and_preserves_original(http_storage, storage_stack):
    api, token = http_storage
    actor = token(uuid7())
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    with Image.new("RGB", (2400, 1600), "orange") as photo, BytesIO() as data:
        photo.save(data, format="JPEG")
        original = data.getvalue()
    ticket = reserve(api, actor, content(original, "image/jpeg"))
    assert put_blob(ticket, original) == 200
    request = request_key()
    confirmed = finalize(api, actor, ticket, request)
    assert confirmed.status_code == 200
    assert finalize(api, actor, ticket, request).json() == confirmed.json()
    object_id = ticket["objectId"]
    for variant, size in (("thumbnail", (320, 213)), ("preview", (960, 640))):
        response = download(api, service, object_id, variant=variant)
        assert response.headers["content-type"] == "image/webp"
        with Image.open(BytesIO(response.content)) as reduced:
            assert reduced.format == "WEBP"
            assert reduced.size == size
    assert download(api, service, object_id).content == original
    assert download(api, service, object_id, variant="original").content == original


@pytest.mark.parametrize("as_file", [True, False], ids=["send-as-file", "corrupt"])
def test_unavailable_variants_never_return_original(
    http_storage, storage_stack, as_file
):
    api, token = http_storage
    actor = token(uuid7())
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    if as_file:
        with Image.new("RGB", (44, 44), "green") as image, BytesIO() as data:
            image.save(data, format="PNG")
            original = data.getvalue()
    else:
        original = b"\x89PNG\r\n\x1a\n" + b"damaged image"
    ticket = reserve(api, actor, content(original, "image/png") | {"asFile": as_file})
    assert put_blob(ticket, original) == 200
    assert finalize(api, actor, ticket).status_code == 200
    object_id = ticket["objectId"]
    route = f"{PRIVATE}/{object_id}/download-ticket"
    body = {"purpose": "message_attachment", "variant": "thumbnail"}
    deadline = time.monotonic() + 10
    while True:
        response = api.post(route, headers=service, json=body)
        if as_file or response.status_code != 409:
            break
        assert time.monotonic() < deadline
        time.sleep(0.1)
    assert response.status_code == 422
    assert response.json() == {"code": "storage.variant_unavailable"}
    assert (
        api.post(route, headers=service, json={**body, "key": "other"}).status_code
        == 422
    )
    assert download(api, service, object_id).content == original


@pytest.mark.parametrize(
    ("image_type", "media_type", "thumbnail", "preview"),
    [
        ("JPEG", "image/jpeg", (160, 320), (480, 960)),
        ("WEBP", "image/webp", (320, 160), (960, 480)),
        ("GIF", "image/gif", (320, 160), (960, 480)),
    ],
)
def test_orientation_and_static_first_frame(
    http_storage, storage_stack, image_type, media_type, thumbnail, preview
):
    api, token = http_storage
    actor = token(uuid7())
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    with Image.new("RGB", (1200, 600), "blue") as photo, BytesIO() as data:
        if image_type == "JPEG":
            exif = Image.Exif()
            exif[274] = 6
            photo.save(data, format=image_type, exif=exif)
        else:
            with Image.new("RGB", photo.size, "yellow") as second:
                photo.save(
                    data,
                    format=image_type,
                    save_all=True,
                    append_images=[second],
                    duration=300,
                )
        original = data.getvalue()
    ticket = reserve(api, actor, content(original, media_type))
    assert put_blob(ticket, original) == 200
    assert finalize(api, actor, ticket).status_code == 200
    object_id = ticket["objectId"]
    for variant, size in (("thumbnail", thumbnail), ("preview", preview)):
        response = download(api, service, object_id, variant=variant)
        with Image.open(BytesIO(response.content)) as reduced:
            assert reduced.size == size
            assert reduced.n_frames == 1
            assert reduced.convert("RGB").getpixel((0, 0))[2] > 230
            assert 274 not in reduced.getexif()
    assert download(api, service, object_id).content == original


def test_legacy_photo_is_generated_on_first_authorized_request(
    http_storage, storage_stack
):
    api, token = http_storage
    _, env = storage_stack
    service = {"X-Service-Token": env["OBJECT_STORAGE_SERVICE_TOKEN"]}
    with Image.new("RGBA", (90, 120), (0, 0, 255, 75)) as image, BytesIO() as data:
        image.save(data, format="PNG")
        original = data.getvalue()
    ticket = reserve(api, token(uuid7()), content(original, "image/png"))
    assert put_blob(ticket, original) == 200
    object_id = ticket["objectId"]
    # Оригинал подтверждён до внедрения очереди. Никаких записей вариантов нет.
    with psycopg.connect(
        host=env["OBJECT_STORAGE_POSTGRES_HOST"],
        port=env["OBJECT_STORAGE_POSTGRES_PORT"],
        dbname=env["OBJECT_STORAGE_POSTGRES_DB"],
        user=env["OBJECT_STORAGE_POSTGRES_USER"],
        password=env["OBJECT_STORAGE_POSTGRES_PASSWORD"],
    ) as database:
        database.execute(
            "UPDATE stored_objects SET status = 'ready' WHERE object_id = %s",
            (object_id,),
        )
    route = f"{PRIVATE}/{object_id}/download-ticket"
    body = {"purpose": "message_attachment", "variant": "thumbnail"}
    assert api.post(route, json=body).status_code == 401
    wrong_purpose = api.post(route, headers=service, json={**body, "purpose": "avatar"})
    assert wrong_purpose.status_code == 404
    pending = api.post(route, headers=service, json=body)
    assert pending.status_code == 409
    assert pending.json() == {"code": "storage.variant_pending"}
    for variant in ("thumbnail", "preview"):
        response = download(api, service, object_id, variant=variant)
        with Image.open(BytesIO(response.content)) as reduced:
            assert reduced.size == (90, 120)
            assert reduced.getpixel((0, 0))[3] == 75
    assert download(api, service, object_id).content == original
