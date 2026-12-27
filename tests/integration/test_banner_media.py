from io import BytesIO
from uuid import uuid7

import pytest
from PIL import Image
from test_storage_minio import (
    OBJECTS,
    content,
    finalize,
    put_blob,
    request_key,
    reserve,
)
from test_storage_minio import http_storage as http_storage
from test_storage_minio import storage_stack as storage_stack

pytestmark = pytest.mark.integration


def test_centered_banner_accepts_fractional_pixel_edges(http_storage):
    api, token = http_storage
    actor = token(uuid7())
    image = BytesIO()
    Image.new("RGB", (1002, 1000), "blue").save(image, "JPEG")
    data = image.getvalue()
    ticket = reserve(api, actor, content(data, "image/jpeg", "profile_banner_source"))
    assert put_blob(ticket, data) == 200
    assert finalize(api, actor, ticket).status_code == 200
    response = api.post(
        f"{OBJECTS}/{ticket['objectId']}/profile-banner/crop",
        headers=actor | request_key(),
        json={"x": 0, "y": 0.312125, "width": 1, "height": 0.37575},
    )
    assert response.status_code == 200, response.text
