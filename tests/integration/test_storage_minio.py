import base64
import hashlib
import json
import secrets
import subprocess
import time
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import uuid7

import boto3
import httpx2
import jwt
import psycopg
import pytest
from botocore.exceptions import ClientError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from PIL import Image

from app.entrypoints.http.main import create_app

pytestmark = pytest.mark.integration
OBJECTS = "/api/v1/objects"
PRIVATE = "/internal/v1/objects"
PDF = b"%PDF-1.4\n%%EOF\n"


@pytest.fixture(scope="module")
def storage_stack(tmp_path_factory):
    try:
        daemon = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=15,
        )
    except FileNotFoundError:
        pytest.skip("Docker is required for PostgreSQL and MinIO integration")
    if daemon.returncode:
        pytest.skip("Docker daemon is unavailable for PostgreSQL and MinIO integration")

    directory = tmp_path_factory.mktemp("object-storage")
    project = "andruha-storage-test-" + secrets.token_hex(6)
    credentials = secrets.token_hex(24)
    minio_user, minio_secret = secrets.token_hex(12), secrets.token_hex(24)
    compose_path = directory / "compose.json"
    health = {"interval": "1s", "timeout": "3s", "retries": 60}
    compose_path.write_text(
        json.dumps(
            {
                "services": {
                    "postgres": {
                        "image": "postgres:17.10-bookworm",
                        "ports": ["127.0.0.1::5432"],
                        "environment": {
                            "POSTGRES_DB": "storage",
                            "POSTGRES_USER": "storage",
                            "POSTGRES_PASSWORD": credentials,
                        },
                        "healthcheck": {
                            **health,
                            "test": [
                                "CMD",
                                "pg_isready",
                                "-U",
                                "storage",
                                "-d",
                                "storage",
                            ],
                        },
                    },
                    "minio": {
                        "image": (
                            "ghcr.io/projekt-manager-org/minio:RELEASE.2025-09-07T16-13-09Z"
                            "@sha256:a1a8bd4ac40ad7881a245bab97323e18f971e4d4cba2c2007ec1bedd21cbaba2"
                        ),
                        "ports": ["127.0.0.1::9000"],
                        "command": ["server", "/data"],
                        "environment": {
                            "MINIO_ROOT_USER": minio_user,
                            "MINIO_ROOT_PASSWORD": minio_secret,
                        },
                        "healthcheck": {
                            **health,
                            "test": [
                                "CMD",
                                "curl",
                                "--fail",
                                "--silent",
                                "http://127.0.0.1:9000/minio/health/live",
                            ],
                        },
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    compose = ["docker", "compose", "-p", project, "-f", str(compose_path)]

    def dc(*args):
        return subprocess.check_output(
            [*compose, *args], text=True, timeout=150
        ).strip()

    try:
        dc("up", "-d", "--wait")
        minio = "http://" + dc("port", "minio", "9000")
        bucket = "media-" + secrets.token_hex(6)
        service_token = secrets.token_hex(24)
        yield (
            dc,
            {
                "OBJECT_STORAGE_ENABLED": "true",
                "OBJECT_STORAGE_INITIALIZE": "true",
                "OBJECT_STORAGE_POSTGRES_HOST": "127.0.0.1",
                "OBJECT_STORAGE_POSTGRES_PORT": dc("port", "postgres", "5432").rsplit(
                    ":", 1
                )[1],
                "OBJECT_STORAGE_POSTGRES_DB": "storage",
                "OBJECT_STORAGE_POSTGRES_USER": "storage",
                "OBJECT_STORAGE_POSTGRES_PASSWORD": credentials,
                "OBJECT_STORAGE_PUBLIC_URL": minio,
                "OBJECT_STORAGE_S3_ENDPOINT": minio,
                "OBJECT_STORAGE_BUCKET": bucket,
                "OBJECT_STORAGE_S3_ACCESS_KEY": minio_user,
                "OBJECT_STORAGE_S3_SECRET_KEY": minio_secret,
                "OBJECT_STORAGE_SERVICE_TOKEN": service_token,
                "OBJECT_STORAGE_UPLOAD_TTL_SECONDS": "8",
                "OBJECT_STORAGE_UPLOADS_PER_HOUR": "6",
                "OBJECT_STORAGE_CLEANUP_GRACE_SECONDS": "0",
                "OBJECT_STORAGE_CLEANUP_INTERVAL_SECONDS": "1",
                "JWT_CLOCK_SKEW_SECONDS": "0",
            },
        )
    finally:
        dc("down", "--volumes")


@pytest.fixture
def http_storage(storage_stack, monkeypatch, tmp_path):
    _, env = storage_stack
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("MUTE_LOGGERS", "httpx2,botocore,uvicorn.access")
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = tmp_path / "public.pem"
    public_key.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    monkeypatch.setenv("JWT_PUBLIC_KEYS", json.dumps({"identity-v1": str(public_key)}))

    def token(
        user_id,
        *,
        token_type="at+jwt",
        kid="identity-v1",
        expires_in=180,
        audience="andruha-object-storage-service",
    ):
        now = datetime.now(UTC)
        access = jwt.encode(
            {
                "iss": "andruha-identity-service",
                "aud": audience,
                "role": "USER",
                "sub": str(user_id),
                "jti": str(uuid7()),
                "iat": now - timedelta(seconds=10),
                "exp": now + timedelta(seconds=expires_in),
            },
            key,
            algorithm="RS256",
            headers={"kid": kid, "typ": token_type},
        )
        return {"Authorization": "Bearer " + access}

    with TestClient(create_app()) as api:
        assert api.get("/health/ready").status_code == 200
        yield api, token


def content(blob, media="application/pdf", purpose="message_attachment"):
    return {
        "purpose": purpose,
        "mediaType": media,
        "sizeBytes": len(blob),
        "sha256Base64": base64.b64encode(hashlib.sha256(blob).digest()).decode(),
    }


def request_key():
    return {"Idempotency-Key": str(uuid7())}


def reserve(api, actor, body):
    response = api.post(OBJECTS + "/uploads", headers=actor | request_key(), json=body)
    assert response.status_code == 200
    return response.json()


def put_blob(ticket, blob):
    upload = ticket["upload"]
    with httpx2.Client(trust_env=False) as client:
        return client.put(
            upload["url"], headers=upload["headers"], content=blob
        ).status_code


def finalize(api, actor, ticket, request=None):
    return api.post(
        f"{OBJECTS}/{ticket['objectId']}/finalize",
        headers=actor | (request or request_key()),
    )


def test_ready_objects_keep_owner_purpose_and_once_only_bytes(
    http_storage, storage_stack
):
    api, token = http_storage
    owner = uuid7()
    actor = token(owner)
    service = {"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]}
    intent = content(PDF)
    ticket = reserve(api, actor, intent)
    object_id = ticket["objectId"]
    request = request_key()
    assert finalize(api, token(uuid7()), ticket).status_code == 404
    assert finalize(api, actor, ticket, request).status_code == 409
    assert put_blob(ticket, PDF) == 200
    confirmed = finalize(api, actor, ticket, request)
    assert confirmed.status_code == 200 and confirmed.json()["status"] == "ready"
    assert put_blob(ticket, PDF) == 412
    assert finalize(api, actor, ticket, request).json() == confirmed.json()
    other_ticket = reserve(api, actor, intent)
    assert (
        finalize(api, actor, other_ticket, request).json()["code"]
        == "storage.idempotency_conflict"
    )

    validate = {
        "objectIds": [object_id],
        "ownerId": str(owner),
        "purpose": "message_attachment",
    }
    assert api.post(PRIVATE + "/validate-use", json=validate).status_code == 401
    assert (
        api.post(
            PRIVATE + "/validate-use",
            headers=service,
            json={**validate, "ownerId": str(uuid7())},
        ).status_code
        == 404
    )
    assert (
        api.post(
            PRIVATE + "/validate-use",
            headers=service,
            json={**validate, "purpose": "avatar"},
        ).status_code
        == 404
    )
    found = api.post(PRIVATE + "/validate-use", headers=service, json=validate)
    assert found.status_code == 200
    assert found.json() == [
        {field: value for field, value in confirmed.json().items() if field != "status"}
    ]
    download = api.post(
        f"{PRIVATE}/{object_id}/download-ticket",
        headers=service,
        json={"purpose": "message_attachment"},
    )
    assert download.status_code == 200
    with httpx2.Client(trust_env=False) as client:
        assert client.get(download.json()["url"]).content == PDF


def test_invalid_access_upload_intent_and_avatar_data(http_storage):
    api, token = http_storage
    owner = uuid7()
    for credentials in (
        token(owner, token_type="JWT"),
        token(owner, kid="untrusted"),
        token(owner, expires_in=-1),
        token(owner, audience="another-service"),
        {"Authorization": "Bearer invalid"},
    ):
        response = api.post(
            OBJECTS + "/uploads", headers=credentials | request_key(), json=content(PDF)
        )
        assert response.status_code == 401
    actor = token(owner)
    for invalid in (
        {**content(PDF), "sizeBytes": 0},
        content(PDF, purpose="avatar"),
        {**content(PDF), "sha256Base64": "!"},
        {**content(PDF), "sha256Base64": "AA=="},
    ):
        assert (
            api.post(
                OBJECTS + "/uploads", headers=actor | request_key(), json=invalid
            ).status_code
            == 422
        )

    broken = b"\x89PNG\r\n\x1a\n" + b"file signature without an image"
    invalid_ticket = reserve(api, actor, content(broken, "image/png", "avatar"))
    assert put_blob(invalid_ticket, broken) == 200
    identify = request_key()
    for _ in range(2):
        assert (
            finalize(api, actor, invalid_ticket, identify).json()["code"]
            == "storage.media_type_mismatch"
        )

    image = BytesIO()
    with Image.new("RGB", (1, 1)) as avatar:
        avatar.save(image, format="PNG")
    blob = image.getvalue()
    ticket = reserve(api, actor, content(blob, "image/png", "avatar"))
    assert put_blob(ticket, blob) == 200
    assert finalize(api, actor, ticket).status_code == 200
    for _ in range(4):
        reserve(api, actor, content(PDF))
    assert (
        api.post(
            OBJECTS + "/uploads", headers=actor | request_key(), json=content(PDF)
        ).status_code
        == 429
    )


def test_dependency_outage_and_expired_cleanup(http_storage, storage_stack):
    api, token = http_storage
    dc, env = storage_stack
    actor = token(uuid7())
    signed = boto3.client(
        "s3",
        endpoint_url=env["OBJECT_STORAGE_S3_ENDPOINT"],
        region_name="us-east-1",
        aws_access_key_id=env["OBJECT_STORAGE_S3_ACCESS_KEY"],
        aws_secret_access_key=env["OBJECT_STORAGE_S3_SECRET_KEY"],
    )
    ready = reserve(api, actor, content(PDF))
    assert put_blob(ready, PDF) == 200
    finalize_request = request_key()
    confirmed = finalize(api, actor, ready, finalize_request)
    assert confirmed.status_code == 200
    dc("pause", "minio")
    try:
        assert api.get("/health/live").status_code == 200
        assert api.get("/health/ready").status_code == 503
        assert finalize(api, actor, ready, finalize_request).json() == confirmed.json()
        unverified = reserve(api, actor, content(PDF))
        assert finalize(api, actor, unverified).status_code == 503
    finally:
        dc("unpause", "minio")
    assert api.get("/health/ready").status_code == 200

    pending = reserve(api, actor, content(PDF))
    assert put_blob(pending, PDF) == 200
    end = time.monotonic() + 18
    while True:
        try:
            signed.head_object(
                Bucket=env["OBJECT_STORAGE_BUCKET"],
                Key=f"message_attachment/{pending['objectId']}",
            )
        except ClientError as error:
            assert error.response["ResponseMetadata"]["HTTPStatusCode"] == 404
            break
        assert time.monotonic() < end, (
            "unfinalized blob was not collected after ticket expiry"
        )
        time.sleep(0.25)
    assert finalize(api, actor, pending).status_code == 410
    assert signed.head_object(
        Bucket=env["OBJECT_STORAGE_BUCKET"],
        Key=f"message_attachment/{ready['objectId']}",
    )["ContentLength"] == len(PDF)


def test_storage_bootstrap_records_an_alembic_revision(http_storage, storage_stack):
    api, _ = http_storage
    _, env = storage_stack
    assert api.get("/health/ready").status_code == 200

    with psycopg.connect(
        host=env["OBJECT_STORAGE_POSTGRES_HOST"],
        port=env["OBJECT_STORAGE_POSTGRES_PORT"],
        dbname=env["OBJECT_STORAGE_POSTGRES_DB"],
        user=env["OBJECT_STORAGE_POSTGRES_USER"],
        password=env["OBJECT_STORAGE_POSTGRES_PASSWORD"],
    ) as database:
        revisions = database.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchall()

    assert revisions == [("0006_attachment_references",)]


def test_attachment_name_and_display_mode_survive_upload(http_storage, storage_stack):
    api, token = http_storage
    owner = uuid7()
    actor = token(owner)
    options = {"fileName": "Лето 2026.PNG", "asFile": True}
    image = BytesIO()
    Image.new("RGB", (4, 3)).save(image, format="PNG")
    blob = image.getvalue()
    intent = content(blob, "image/png") | options
    key = request_key()
    response = api.post(OBJECTS + "/uploads", headers=actor | key, json=intent)
    assert response.status_code == 200
    ticket = response.json()
    conflict = api.post(
        OBJECTS + "/uploads",
        headers=actor | key,
        json=intent | {"fileName": "Другая.png"},
    )
    assert conflict.status_code == 409
    assert put_blob(ticket, blob) == 200
    ready = finalize(api, actor, ticket).json()
    assert ready["fileName"] == "Лето 2026.PNG" and ready["asFile"] is True
    found = api.post(
        PRIVATE + "/validate-use",
        headers={"X-Service-Token": storage_stack[1]["OBJECT_STORAGE_SERVICE_TOKEN"]},
        json={
            "objectIds": [ticket["objectId"]],
            "ownerId": str(owner),
            "purpose": "message_attachment",
        },
    )
    assert found.json() == [{k: v for k, v in ready.items() if k != "status"}]
