"""Контракт между карточкой группы в Messages и приватными объектами Storage."""

from io import BytesIO
from uuid import uuid7

import httpx2
import pytest
from PIL import Image
from test_storage_minio import (
    OBJECTS,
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


def _upload(api, actor, data, media_type, purpose):
    ticket = reserve(api, actor, content(data, media_type, purpose))
    assert put_blob(ticket, data) == 200
    assert finalize(api, actor, ticket).status_code == 200
    return ticket["objectId"]


def _download(api, service, object_id, purpose):
    ticket = api.post(
        f"{PRIVATE}/{object_id}/download-ticket",
        headers=service,
        json={"purpose": purpose},
    )
    assert ticket.status_code == 200
    assert ticket.headers["cache-control"] == "no-store"
    with httpx2.Client(trust_env=False) as client:
        response = client.get(ticket.json()["url"])
        assert response.status_code == 200
        return response.content


def test_group_banner_requires_matching_owner_source_rendition_and_poster(
    http_storage, storage_stack
):
    api, token = http_storage
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    owner, successor = uuid7(), uuid7()
    actor = token(owner)
    animation = BytesIO()
    Image.new("RGB", (320, 240), "blue").save(
        animation,
        "GIF",
        save_all=True,
        append_images=[Image.new("RGB", (320, 240), "red")],
        duration=100,
    )
    source = _upload(
        api, actor, animation.getvalue(), "image/gif", "profile_banner_source"
    )
    crop_path = f"{OBJECTS}/{source}/profile-banner/crop"
    crop = {"x": 0, "y": 0.25, "width": 1, "height": 0.5}
    result = api.post(crop_path, headers=actor | request_key(), json=crop)
    assert result.status_code == 200
    banner = result.json()
    assert banner["sourceObjectId"] == source
    assert banner["objectId"] != banner["posterId"]
    validate = PRIVATE + "/validate-profile-banner"
    body = {"ownerId": str(owner), **banner}
    checked = api.post(validate, headers=service, json=body)
    assert checked.status_code == 200
    assert checked.json() == {"ready": True, "crop": crop}
    for change in (
        {"ownerId": str(successor)},
        {"posterId": banner["objectId"]},
        {"sourceObjectId": banner["posterId"]},
    ):
        rejected = api.post(validate, headers=service, json=body | change)
        assert rejected.status_code == 404
    other = token(successor)
    denied = api.post(crop_path, headers=other | request_key(), json=crop)
    assert denied.status_code == 404
    path = f"{PRIVATE}/{source}/download-ticket"
    public = api.post(path, headers=actor, json={"purpose": "profile_banner_source"})
    assert public.status_code == 401
    wrong_purpose = api.post(path, headers=service, json={"purpose": "profile_banner"})
    assert wrong_purpose.status_code == 404
    original = _download(api, service, source, "profile_banner_source")
    assert original == animation.getvalue()
    visible = _download(api, service, banner["objectId"], "profile_banner")
    poster = _download(api, service, banner["posterId"], "profile_banner")
    with Image.open(BytesIO(visible)) as video, Image.open(BytesIO(poster)) as still:
        assert video.n_frames == 2
        assert still.n_frames == 1
    # Новый владелец может сделать свой кадр из опубликованного изображения.
    new_source = _upload(api, other, visible, "image/webp", "profile_banner_source")
    new_result = api.post(
        f"{OBJECTS}/{new_source}/profile-banner/crop",
        headers=other | request_key(),
        json={"x": 0, "y": 0, "width": 1, "height": 1},
    )
    assert new_result.status_code == 200
    assert new_result.json()["sourceObjectId"] == new_source
    confirmed = api.post(
        validate,
        headers=service,
        json={"ownerId": str(successor), **new_result.json()},
    )
    assert confirmed.status_code == 200


def test_group_avatar_and_source_must_both_be_ready_and_owned_by_the_editor(
    http_storage, storage_stack
):
    api, token = http_storage
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    owner, successor = uuid7(), uuid7()
    actor = token(owner)
    original, cropped = BytesIO(), BytesIO()
    with Image.new("RGB", (192, 128), "orange") as photo:
        photo.save(original, "PNG")
        photo.crop((0, 0, 128, 128)).save(cropped, "PNG")
    avatar = _upload(api, actor, cropped.getvalue(), "image/png", "avatar")
    source = reserve(api, actor, content(original.getvalue(), "image/png", "avatar"))
    assert put_blob(source, original.getvalue()) == 200
    fields = {
        "ownerId": str(owner),
        "objectIds": [avatar, source["objectId"]],
        "purpose": "avatar",
    }
    check = PRIVATE + "/validate-use"
    assert api.post(check, headers=service, json=fields).status_code == 404
    assert finalize(api, actor, source).status_code == 200
    accepted = api.post(check, headers=service, json=fields)
    assert accepted.status_code == 200
    assert [item["objectId"] for item in accepted.json()] == fields["objectIds"]
    assert _download(api, service, avatar, "avatar") == cropped.getvalue()
    assert _download(api, service, source["objectId"], "avatar") == original.getvalue()
    replacement = _upload(
        api, token(successor), cropped.getvalue(), "image/png", "avatar"
    )
    forged = {
        "purpose": "avatar",
        "objectIds": [replacement, source["objectId"]],
        "ownerId": str(successor),
    }
    assert api.post(check, headers=service, json=forged).status_code == 404
