from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from app.core.storage import StorageSettings
from app.domain.storage import ObjectStatus, Purpose, StoredObject, UploadIntent
from app.infrastructure.minio import MinioBlobs


def test_private_bucket_uses_distinct_upload_and_download_signatures(monkeypatch):
    for name, value in {
        "ENABLED": "true",
        "POSTGRES_HOST": "postgres",
        "POSTGRES_DB": "storage",
        "POSTGRES_USER": "storage",
        "POSTGRES_PASSWORD": "local",
        "S3_ENDPOINT": "https://s3.example.org",
        "PUBLIC_URL": "https://s3.example.org",
        "BUCKET": "private",
        "S3_ACCESS_KEY": "writer",
        "S3_SECRET_KEY": "write-secret",
        "S3_READ_ACCESS_KEY": "reader",
        "S3_READ_SECRET_KEY": "read-secret",
        "S3_REGION": "ru-central1",
        "SERVICE_TOKEN": "local",
    }.items():
        monkeypatch.setenv(f"OBJECT_STORAGE_{name}", value)
    monkeypatch.setenv("JWT_PUBLIC_KEYS", '{"test": "test.pem"}')
    settings = StorageSettings.from_env()
    assert settings is not None
    blobs = MinioBlobs(settings)
    now = datetime(2026, 12, 12, tzinfo=UTC)
    stored = StoredObject(
        UUID(int=1),
        UUID(int=2),
        UploadIntent(Purpose.ATTACHMENT, "image/png", 100, bytes(32)),
        ObjectStatus.READY,
        now,
        now + timedelta(minutes=10),
    )

    upload = blobs.sign_upload(stored, 600)
    download = blobs.sign_download(stored, 300)

    for url, account in ((upload.url, "writer"), (download, "reader")):
        path = urlsplit(url)
        assert path.hostname == "s3.example.org"
        assert path.path == f"/private/{stored.key}"
        credential = parse_qs(path.query)["X-Amz-Credential"][0]
        assert credential.startswith(f"{account}/")
        assert credential.endswith("/ru-central1/s3/aws4_request")
