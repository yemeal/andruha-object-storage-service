import time
from io import BytesIO
from uuid import uuid7

import boto3
import pytest
from botocore.exceptions import ClientError
from PIL import Image
from test_storage_minio import PRIVATE, content, finalize, put_blob, reserve
from test_storage_minio import http_storage as http_storage
from test_storage_minio import storage_stack as storage_stack

pytestmark = pytest.mark.integration


def test_only_last_message_releases_the_photo_and_its_variants(
    http_storage, storage_stack
):
    api, token = http_storage
    _, env = storage_stack
    owner = uuid7()
    actor = token(owner)
    service = {"X-Service-Token": env["OBJECT_STORAGE_SERVICE_TOKEN"]}
    image = BytesIO()
    Image.new("RGB", (1050, 700), "red").save(image, "JPEG")
    data = image.getvalue()
    ticket = reserve(api, actor, content(data, "image/jpeg"))
    assert put_blob(ticket, data) == 200
    assert finalize(api, actor, ticket).status_code == 200
    object_id = ticket["objectId"]
    storage = boto3.client(
        "s3",
        endpoint_url=env["OBJECT_STORAGE_S3_ENDPOINT"],
        aws_access_key_id=env["OBJECT_STORAGE_S3_ACCESS_KEY"],
        aws_secret_access_key=env["OBJECT_STORAGE_S3_SECRET_KEY"],
    )

    def count():
        found = 0
        for suffix in ("", "/v1/320.webp", "/v1/960.webp"):
            try:
                storage.head_object(
                    Bucket=env["OBJECT_STORAGE_BUCKET"],
                    Key=f"message_attachment/{object_id}{suffix}",
                )
                found += 1
            except ClientError as error:
                if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                    raise
        return found

    def wait_for_count(expected):
        deadline = time.monotonic() + 18
        while count() != expected and time.monotonic() < deadline:
            time.sleep(0.1)
        assert count() == expected

    wait_for_count(3)
    ids = {"ownerId": str(owner), "objectIds": [object_id]}
    first, second = str(uuid7()), str(uuid7())
    for key in (first, first, second):
        assert (
            api.post(
                PRIVATE + "/validate-use",
                headers=service | {"X-Client-Message-Id": key},
                json=ids | {"purpose": "message_attachment"},
            ).status_code
            == 200
        )

    release = PRIVATE + "/release-use"
    body = ids | {"clientMessageId": first}
    assert api.post(release, json=body).status_code == 401
    for _ in range(2):
        assert api.post(release, headers=service, json=body).status_code == 200
    download = f"{PRIVATE}/{object_id}/download-ticket"
    assert (
        api.post(
            download, headers=service, json={"purpose": "message_attachment"}
        ).status_code
        == 200
    )
    assert count() == 3
    for _ in range(2):
        assert (
            api.post(
                release, headers=service, json=ids | {"clientMessageId": second}
            ).status_code
            == 200
        )
    assert (
        api.post(
            download, headers=service, json={"purpose": "message_attachment"}
        ).status_code
        == 404
    )
    wait_for_count(0)
