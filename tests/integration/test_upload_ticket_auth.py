from fastapi.testclient import TestClient

from app.entrypoints.http.main import create_app


def test_upload_ticket_requires_an_access_token() -> None:
    with TestClient(create_app()) as client:
        response = client.post(
            "/api/v1/objects/uploads",
            headers={"Idempotency-Key": "018f4bfd-2cfb-7ec4-a565-2ab4cb21875b"},
            json={
                "purpose": "message_attachment",
                "mediaType": "application/pdf",
                "sizeBytes": 5,
                "sha256Base64": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
            },
        )

    assert response.status_code == 401
