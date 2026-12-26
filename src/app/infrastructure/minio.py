"""Подписывает операции и проверяет загруженные байты в приватном S3."""

import hashlib
from contextlib import closing
from io import BytesIO
from threading import BoundedSemaphore

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image, UnidentifiedImageError

from app.application.services.banners import RenderedBanner
from app.application.services.storage import SignedUpload
from app.application.services.variants import PreparedVariants
from app.core.storage import StorageSettings
from app.domain.banners import BannerCrop
from app.domain.storage import (
    VARIANT_SIZES,
    VARIANT_TYPE,
    InvalidObjectContentError,
    Purpose,
    StorageError,
    StoredObject,
    Variant,
)
from app.infrastructure.banners import BannerRenderer
from app.infrastructure.media import MediaRenderer

CHUNK_BYTES = 64 * 1024
MAX_AVATAR_SIDE = 4096
AVATAR_FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}


class MinioBlobs:
    def __init__(self, settings: StorageSettings) -> None:
        session = boto3.session.Session(
            aws_access_key_id=settings.access_key,
            aws_secret_access_key=settings.secret_key,
            region_name=settings.region,
        )
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=2,
            read_timeout=4,
            retries={"total_max_attempts": 1},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
        )
        self._writer = session.client(
            "s3", endpoint_url=settings.endpoint, config=config
        )
        self._upload_signer = session.client(
            "s3", endpoint_url=settings.public_endpoint, config=config
        )
        self._reader = self._writer
        self._download_signer = self._upload_signer
        if settings.read_access_key:
            reader = boto3.session.Session(
                aws_access_key_id=settings.read_access_key,
                aws_secret_access_key=settings.read_secret_key,
                region_name=settings.region,
            )
            self._reader = reader.client(
                "s3", endpoint_url=settings.endpoint, config=config
            )
            self._download_signer = reader.client(
                "s3", endpoint_url=settings.public_endpoint, config=config
            )
        self._bucket = settings.bucket
        self._buffers = BoundedSemaphore(2)
        self._banner_renderer = BannerRenderer(settings.banner_limits)

    def initialize(self) -> None:
        try:
            self._reader.head_bucket(Bucket=self._bucket)
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            try:
                self._writer.create_bucket(Bucket=self._bucket)
            except ClientError as conflict:
                if conflict.response["Error"]["Code"] != "BucketAlreadyOwnedByYou":
                    raise

    def ready(self) -> bool:
        try:
            self._reader.head_bucket(Bucket=self._bucket)
        except BotoCoreError, ClientError:
            return False
        return True

    def sign_upload(self, stored: StoredObject, expires_in: int) -> SignedUpload:
        intent = stored.intent
        try:
            url = self._upload_signer.generate_presigned_url(
                "put_object",
                Params={
                    "Bucket": self._bucket,
                    "Key": stored.key,
                    "ContentType": intent.media_type,
                    "ContentLength": intent.size_bytes,
                    "ChecksumSHA256": intent.sha256_base64,
                    "IfNoneMatch": "*",
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as error:
            raise StorageError("backend_unavailable") from error
        return SignedUpload(
            url,
            {
                "Content-Type": intent.media_type,
                "Content-Length": str(intent.size_bytes),
                "x-amz-checksum-sha256": intent.sha256_base64,
                "If-None-Match": "*",
            },
        )

    def inspect(self, stored: StoredObject) -> bytes | PreparedVariants | None:
        if stored.intent.purpose is Purpose.PROFILE_BANNER_SOURCE:
            with self._buffers:
                self._banner_renderer.verify(
                    self.read_original(stored), stored.intent.media_type
                )
            return None
        if stored.intent.needs_variants:
            # Не держим оригиналы в памяти вне ограниченного числа декодеров.
            with self._buffers:
                source = self.read_original(stored)
                try:
                    return MediaRenderer().prepare(source, stored.intent.media_type)
                except StorageError:
                    # Отказ или медленное декодирование не блокирует отправку файла.
                    # Фоновый worker продолжит существующий процесс генерации.
                    return source
        return self._inspect(stored, capture=False)

    def render_banner(self, stored: StoredObject, crop: BannerCrop) -> RenderedBanner:
        with self._buffers:
            return self._banner_renderer.crop(
                self.read_original(stored), stored.intent.media_type, crop
            )

    def put_banner(self, stored: StoredObject, content: bytes) -> None:
        if (
            stored.intent.purpose is not Purpose.PROFILE_BANNER
            or len(content) != stored.intent.size_bytes
            or hashlib.sha256(content).digest() != stored.intent.sha256
        ):
            raise StorageError("backend_unavailable")
        try:
            self._writer.put_object(
                Bucket=self._bucket,
                Key=stored.key,
                Body=content,
                ContentType=stored.intent.media_type,
                CacheControl="private, no-store",
                IfNoneMatch="*",
            )
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                raise StorageError("backend_unavailable") from error
            self.read_original(stored)
        except BotoCoreError as error:
            raise StorageError("backend_unavailable") from error

    def read_original(self, stored: StoredObject) -> bytes:
        content = self._inspect(stored, capture=True)
        if content is None:
            raise StorageError("object_not_uploaded")
        return content

    def _inspect(self, stored: StoredObject, *, capture: bool) -> bytes | None:
        intent = stored.intent
        try:
            result = self._reader.get_object(Bucket=self._bucket, Key=stored.key)
            with closing(result["Body"]) as stream:
                if result["ContentLength"] != intent.size_bytes:
                    raise InvalidObjectContentError("size_mismatch")
                if result["ContentType"] != intent.media_type:
                    raise InvalidObjectContentError("media_type_mismatch")
                digest = hashlib.sha256()
                size = 0
                header = b""
                avatar = intent.purpose is Purpose.AVATAR
                buffer = BytesIO() if avatar or capture else None
                for chunk in stream.iter_chunks(CHUNK_BYTES):
                    size += len(chunk)
                    if size > intent.size_bytes:
                        raise InvalidObjectContentError("size_mismatch")
                    digest.update(chunk)
                    if len(header) < 32:
                        header += chunk[: 32 - len(header)]
                    if buffer is not None:
                        buffer.write(chunk)
                if size != intent.size_bytes:
                    raise InvalidObjectContentError("size_mismatch")
                if digest.digest() != intent.sha256:
                    raise InvalidObjectContentError("checksum_mismatch")
                if _detect_media_type(header) != intent.media_type:
                    raise InvalidObjectContentError("media_type_mismatch")
                if buffer is not None and avatar:
                    _verify_avatar(buffer, intent.media_type)
                return buffer.getvalue() if capture and buffer is not None else None
        except ClientError as error:
            if error.response["Error"]["Code"] == "NoSuchKey":
                raise StorageError("object_not_uploaded") from error
            raise StorageError("backend_unavailable") from error
        except BotoCoreError as error:
            raise StorageError("backend_unavailable") from error

    def put_variant(
        self, stored: StoredObject, variant: Variant, content: bytes
    ) -> None:
        if variant is Variant.ORIGINAL:
            raise StorageError("variant_unavailable")
        try:
            self._writer.put_object(
                Bucket=self._bucket,
                Key=stored.variant_key(variant),
                Body=content,
                ContentType=VARIANT_TYPE,
                CacheControl="private, no-store",
                IfNoneMatch="*",
            )
        except ClientError as error:
            # После сбоя между PUT и публикацией в БД файл уже может существовать.
            if error.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
                raise StorageError("backend_unavailable") from error
        except BotoCoreError as error:
            raise StorageError("backend_unavailable") from error

    def sign_download(
        self, stored: StoredObject, expires_in: int, variant: Variant = Variant.ORIGINAL
    ) -> str:
        try:
            return self._download_signer.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self._bucket,
                    "Key": stored.variant_key(variant),
                    "ResponseContentType": stored.intent.media_type
                    if variant is Variant.ORIGINAL
                    else VARIANT_TYPE,
                    "ResponseContentDisposition": "attachment",
                    "ResponseCacheControl": "private, no-store",
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as error:
            raise StorageError("backend_unavailable") from error

    def delete(self, stored: StoredObject) -> None:
        try:
            if stored.intent.needs_variants:
                for variant in VARIANT_SIZES:
                    self._writer.delete_object(
                        Bucket=self._bucket, Key=stored.variant_key(variant)
                    )
            self._writer.delete_object(Bucket=self._bucket, Key=stored.key)
        except (BotoCoreError, ClientError) as error:
            raise StorageError("backend_unavailable") from error


def _detect_media_type(header: bytes) -> str | None:
    for signature, media_type in (
        (b"\xff\xd8\xff", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"GIF87a", "image/gif"),
        (b"GIF89a", "image/gif"),
        (b"OggS", "audio/ogg"),
        (b"%PDF-", "application/pdf"),
        (b"ID3", "audio/mpeg"),
    ):
        if header.startswith(signature):
            return media_type
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    if header[4:8] == b"ftyp":
        return "video/mp4"
    if (
        len(header) >= 4
        and header[0] == 0xFF
        and header[1] & 0xE0 == 0xE0
        and header[1] & 0x06
    ):
        return "audio/mpeg"
    return None


def _verify_avatar(blob: BytesIO, media_type: str) -> None:
    try:
        with Image.open(blob, formats=[AVATAR_FORMATS[media_type]]) as avatar:
            if max(avatar.size) > MAX_AVATAR_SIDE:
                raise InvalidObjectContentError("avatar_dimensions_out_of_range")
            avatar.verify()
        blob.seek(0)
        with Image.open(blob, formats=[AVATAR_FORMATS[media_type]]) as avatar:
            avatar.load()
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        Image.DecompressionBombError,
    ) as error:
        raise InvalidObjectContentError("media_type_mismatch") from error
