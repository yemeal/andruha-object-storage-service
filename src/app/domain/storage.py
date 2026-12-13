"""Назначение, ограничения и состояние объекта."""

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

MIB = 1024**2
AVATAR_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
ATTACHMENT_TYPES = AVATAR_TYPES | {
    "image/gif",
    "video/mp4",
    "audio/mpeg",
    "audio/ogg",
    "application/pdf",
}
AVATAR_MAX_BYTES = 5 * MIB
ATTACHMENT_MAX_BYTES = 25 * MIB
MAX_FILE_NAME_LENGTH = 255
INVALID_FILE_NAME = re.compile(r"[/\\\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


class StorageError(Exception):
    """Стабильная причина отказа операции с объектом."""


class InvalidObjectContentError(StorageError):
    """Загруженное содержимое окончательно не прошло проверку."""


class Purpose(StrEnum):
    AVATAR = "avatar"
    ATTACHMENT = "message_attachment"


class ObjectStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    REJECTED = "rejected"
    EXPIRED = "expired"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True)
class UploadIntent:
    purpose: Purpose
    media_type: str
    size_bytes: int
    sha256: bytes
    file_name: str | None = None
    as_file: bool = False

    def __post_init__(self) -> None:
        if self.purpose is Purpose.AVATAR and (
            self.file_name is not None or self.as_file
        ):
            raise StorageError("invalid_attachment_options")
        if self.file_name is not None and (
            not self.file_name.strip(" .")
            or len(self.file_name) > MAX_FILE_NAME_LENGTH
            or INVALID_FILE_NAME.search(self.file_name)
        ):
            raise StorageError("invalid_file_name")

    @classmethod
    def create(
        cls,
        purpose: Purpose,
        media_type: str,
        size: int,
        checksum: str,
        *,
        file_name: str | None = None,
        as_file: bool = False,
    ) -> UploadIntent:
        media_type = media_type.strip().lower()
        max_bytes, allowed = (
            (AVATAR_MAX_BYTES, AVATAR_TYPES)
            if purpose is Purpose.AVATAR
            else (ATTACHMENT_MAX_BYTES, ATTACHMENT_TYPES)
        )
        if not 0 < size <= max_bytes:
            raise StorageError("size_out_of_range")
        if media_type not in allowed:
            raise StorageError("media_type_not_allowed")
        try:
            digest = base64.b64decode(checksum, validate=True)
        except (binascii.Error, ValueError) as error:
            raise StorageError("invalid_checksum") from error
        if len(digest) != 32 or base64.b64encode(digest).decode("ascii") != checksum:
            raise StorageError("invalid_checksum")
        return cls(purpose, media_type, size, digest, file_name, as_file)

    @property
    def sha256_base64(self) -> str:
        return base64.b64encode(self.sha256).decode("ascii")


@dataclass(frozen=True, slots=True)
class StoredObject:
    object_id: UUID
    owner_id: UUID
    intent: UploadIntent
    status: ObjectStatus
    created_at: datetime
    upload_expires_at: datetime
    rejection: str | None = None

    @property
    def key(self) -> str:
        return f"{self.intent.purpose}/{self.object_id}"
