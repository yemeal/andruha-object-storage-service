"""Настройки Object Storage для окружения с PostgreSQL и S3."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from app.domain.banners import BannerLimits

UPLOAD_TTL_SECONDS = 600
DOWNLOAD_TTL_SECONDS = 300


@dataclass(frozen=True, slots=True)
class PostgresStorageSettings:
    host: str
    port: int
    database: str
    user: str
    password: str = field(repr=False)

    @classmethod
    def from_env(cls) -> PostgresStorageSettings:
        return cls(
            host=_required("OBJECT_STORAGE_POSTGRES_HOST"),
            port=_seconds("OBJECT_STORAGE_POSTGRES_PORT", 5432),
            database=_required("OBJECT_STORAGE_POSTGRES_DB"),
            user=_required("OBJECT_STORAGE_POSTGRES_USER"),
            password=_required("OBJECT_STORAGE_POSTGRES_PASSWORD"),
        )


@dataclass(frozen=True, slots=True)
class StorageSettings:
    postgres: PostgresStorageSettings
    endpoint: str
    public_endpoint: str
    bucket: str
    access_key: str = field(repr=False)
    secret_key: str = field(repr=False)
    service_token: str = field(repr=False)
    jwt_public_keys: dict[str, Path]
    jwt_issuer: str
    jwt_audience: str
    jwt_clock_skew_seconds: int
    upload_ttl_seconds: int
    download_ttl_seconds: int
    uploads_per_hour: int
    cleanup_interval_seconds: int
    cleanup_grace_seconds: int
    initialize: bool
    region: str = "us-east-1"
    read_access_key: str | None = field(default=None, repr=False)
    read_secret_key: str | None = field(default=None, repr=False)
    create_bucket: bool = True
    banner_limits: BannerLimits = field(default_factory=BannerLimits)

    def __post_init__(self) -> None:
        if bool(self.read_access_key) != bool(self.read_secret_key):
            raise ValueError("Both S3 reader credentials must be configured")

    @classmethod
    def from_env(cls) -> StorageSettings | None:
        if os.getenv("OBJECT_STORAGE_ENABLED", "false").lower() != "true":
            return None
        key_paths = json.loads(os.environ["JWT_PUBLIC_KEYS"])
        if not isinstance(key_paths, dict) or not key_paths:
            raise ValueError("JWT_PUBLIC_KEYS must define trusted key paths")
        return cls(
            postgres=PostgresStorageSettings.from_env(),
            endpoint=_endpoint("OBJECT_STORAGE_S3_ENDPOINT"),
            public_endpoint=_endpoint("OBJECT_STORAGE_PUBLIC_URL"),
            bucket=_required("OBJECT_STORAGE_BUCKET"),
            access_key=_required("OBJECT_STORAGE_S3_ACCESS_KEY"),
            secret_key=_required("OBJECT_STORAGE_S3_SECRET_KEY"),
            region=os.getenv("OBJECT_STORAGE_S3_REGION", "us-east-1"),
            read_access_key=os.getenv("OBJECT_STORAGE_S3_READ_ACCESS_KEY"),
            read_secret_key=os.getenv("OBJECT_STORAGE_S3_READ_SECRET_KEY"),
            create_bucket=os.getenv("OBJECT_STORAGE_CREATE_BUCKET", "true").lower()
            == "true",
            service_token=_required("OBJECT_STORAGE_SERVICE_TOKEN"),
            jwt_public_keys={key: Path(path) for key, path in key_paths.items()},
            jwt_issuer=os.getenv("JWT_ISSUER", "andruha-identity-service"),
            jwt_audience=os.getenv("JWT_AUDIENCE", "andruha-object-storage-service"),
            jwt_clock_skew_seconds=_seconds("JWT_CLOCK_SKEW_SECONDS", 30, minimum=0),
            upload_ttl_seconds=_seconds(
                "OBJECT_STORAGE_UPLOAD_TTL_SECONDS", UPLOAD_TTL_SECONDS
            ),
            download_ttl_seconds=_seconds(
                "OBJECT_STORAGE_DOWNLOAD_TTL_SECONDS", DOWNLOAD_TTL_SECONDS
            ),
            uploads_per_hour=_seconds("OBJECT_STORAGE_UPLOADS_PER_HOUR", 60),
            cleanup_interval_seconds=_seconds(
                "OBJECT_STORAGE_CLEANUP_INTERVAL_SECONDS", 30
            ),
            cleanup_grace_seconds=_seconds(
                "OBJECT_STORAGE_CLEANUP_GRACE_SECONDS", 60, minimum=0
            ),
            initialize=os.getenv("OBJECT_STORAGE_INITIALIZE", "false").lower()
            == "true",
            banner_limits=BannerLimits(
                max_bytes=_seconds(
                    "OBJECT_STORAGE_BANNER_MAX_BYTES", BannerLimits().max_bytes
                ),
                max_side=_seconds(
                    "OBJECT_STORAGE_BANNER_MAX_SIDE", BannerLimits().max_side
                ),
                max_frames=_seconds(
                    "OBJECT_STORAGE_BANNER_MAX_FRAMES", BannerLimits().max_frames
                ),
                max_duration_ms=_seconds(
                    "OBJECT_STORAGE_BANNER_MAX_DURATION_MS",
                    BannerLimits().max_duration_ms,
                ),
                max_total_pixels=_seconds(
                    "OBJECT_STORAGE_BANNER_MAX_TOTAL_PIXELS",
                    BannerLimits().max_total_pixels,
                ),
            ),
        )


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} must be configured")
    return value


def _endpoint(name: str) -> str:
    value = _required(name)
    url = urlsplit(value)
    if (
        url.scheme not in {"http", "https"}
        or not url.hostname
        or url.username
        or url.password
        or url.path not in {"", "/"}
        or url.query
        or url.fragment
    ):
        raise ValueError(f"{name} must be an HTTP(S) origin")
    return value.rstrip("/")


def _seconds(name: str, default: int, *, minimum: int = 1) -> int:
    value = int(os.getenv(name, str(default)))
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value
