from uuid import uuid7

import pytest
from test_storage_minio import PDF, PRIVATE, content, finalize, put_blob, reserve
from test_storage_minio import http_storage as http_storage
from test_storage_minio import storage_stack as storage_stack

pytestmark = pytest.mark.integration


def test_untracked_and_foreign_references_never_authorize_cleanup(
    http_storage, storage_stack
):
    api, token = http_storage
    owner = uuid7()
    actor = token(owner)
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    ticket = reserve(api, actor, content(PDF))
    assert put_blob(ticket, PDF) == 200
    assert finalize(api, actor, ticket).status_code == 200
    photo = ticket["objectId"]
    ids = {"ownerId": str(owner), "objectIds": [photo]}
    use = ids | {"purpose": "message_attachment"}
    client_id = str(uuid7())
    bound = service | {"X-Client-Message-Id": client_id}
    release = ids | {"clientMessageId": client_id}
    assert (
        api.post(PRIVATE + "/validate-use", headers=bound, json=use).status_code == 200
    )
    for change in ({"ownerId": str(uuid7())}, {"clientMessageId": str(uuid7())}):
        response = api.post(
            PRIVATE + "/release-use", headers=service, json=release | change
        )
        assert response.status_code == 200
    # Вызов от предыдущей версии Messages уже не позволяет считать ссылки полными.
    assert (
        api.post(PRIVATE + "/validate-use", headers=service, json=use).status_code
        == 200
    )
    assert (
        api.post(PRIVATE + "/release-use", headers=service, json=release).status_code
        == 200
    )
    download = api.post(
        f"{PRIVATE}/{photo}/download-ticket",
        headers=service,
        json={"purpose": "message_attachment"},
    )
    assert download.status_code == 200
