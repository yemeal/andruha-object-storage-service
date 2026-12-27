from io import BytesIO
from uuid import uuid7

import boto3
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


def test_static_banner_and_poster_share_one_object_even_on_retry(
    http_storage, storage_stack
):
    api, token = http_storage
    _, env = storage_stack
    owner = uuid7()
    actor = token(owner)
    image = BytesIO()
    Image.new("RGB", (800, 300), "blue").save(image, "PNG")
    data = image.getvalue()
    ticket = reserve(api, actor, content(data, "image/png", "profile_banner_source"))
    assert put_blob(ticket, data) == 200
    assert finalize(api, actor, ticket).status_code == 200
    crop = {"x": 0, "y": 0, "width": 1, "height": 1}
    headers = actor | request_key()
    path = f"{OBJECTS}/{ticket['objectId']}/profile-banner/crop"
    result = api.post(path, headers=headers, json=crop)
    assert result.status_code == 200
    assert api.post(path, headers=headers, json=crop).json() == result.json()
    banner = result.json()
    storage = boto3.client(
        "s3",
        endpoint_url=env["OBJECT_STORAGE_S3_ENDPOINT"],
        aws_access_key_id=env["OBJECT_STORAGE_S3_ACCESS_KEY"],
        aws_secret_access_key=env["OBJECT_STORAGE_S3_SECRET_KEY"],
    )
    objects = storage.list_objects_v2(
        Bucket=env["OBJECT_STORAGE_BUCKET"], Prefix="profile_banner/"
    )
    assert objects["KeyCount"] == 1
    assert banner["objectId"] == banner["posterId"]
    verified = api.post(
        PRIVATE + "/validate-profile-banner",
        headers={"X-Service-Token": env["OBJECT_STORAGE_SERVICE_TOKEN"]},
        json={"ownerId": str(owner), **banner},
    )
    assert verified.status_code == 200
