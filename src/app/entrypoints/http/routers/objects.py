"""Публичные билеты владельца и внутренняя проверка ссылок Messages."""

import base64
import hmac
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.domain.banners import BannerCrop
from app.domain.storage import (
    MAX_FILE_NAME_LENGTH,
    ObjectStatus,
    Purpose,
    StorageError,
    StoredObject,
    UploadIntent,
    Variant,
)
from app.infrastructure.storage_runtime import StorageRuntime

router = APIRouter(prefix="/api/v1/objects", tags=["objects"])
internal = APIRouter(prefix="/internal/v1/objects", include_in_schema=False)
_bearer = HTTPBearer(auto_error=False)
IdempotencyKey = Annotated[UUID, Header(alias="Idempotency-Key")]
_ERROR_STATUS = {
    "backend_unavailable": 503,
    "idempotency_conflict": 409,
    "object_not_pending": 409,
    "object_not_uploaded": 409,
    "object_not_found": 404,
    "upload_expired": 410,
    "size_out_of_range": 422,
    "media_type_not_allowed": 422,
    "invalid_checksum": 422,
    "invalid_file_name": 422,
    "invalid_attachment_options": 422,
    "size_mismatch": 422,
    "media_type_mismatch": 422,
    "checksum_mismatch": 422,
    "avatar_dimensions_out_of_range": 422,
    "banner_dimensions_out_of_range": 422,
    "banner_animation_out_of_range": 422,
    "banner_crop_invalid": 422,
    "upload_limit_reached": 429,
    "variant_pending": 409,
    "variant_unavailable": 422,
}


def get_runtime(request: Request) -> StorageRuntime:
    runtime = request.app.state.storage_runtime
    if not isinstance(runtime, StorageRuntime):
        raise StorageError("backend_unavailable")
    return runtime


def access_actor(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> UUID:
    if credentials is not None:
        actor = get_runtime(request).auth.actor(credentials.credentials)
        if actor is not None:
            return actor
    raise HTTPException(
        401, "authentication required", headers={"WWW-Authenticate": "Bearer"}
    )


def storage_error(_request: Request, error: Exception) -> JSONResponse:
    code = str(error)
    headers = {"Cache-Control": "no-store"}
    if code == "variant_pending":
        headers["Retry-After"] = "1"
    return JSONResponse(
        {"code": f"storage.{code}"},
        status_code=_ERROR_STATUS.get(code, 503),
        headers=headers,
    )


class UploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: Purpose
    media_type: Annotated[str, Field(alias="mediaType", max_length=80)]
    size_bytes: Annotated[StrictInt, Field(alias="sizeBytes")]
    sha256_base64: Annotated[str, Field(alias="sha256Base64", max_length=44)]
    file_name: str | None = Field(
        default=None, alias="fileName", max_length=MAX_FILE_NAME_LENGTH
    )
    as_file: StrictBool = Field(default=False, alias="asFile")


class UploadDescription(BaseModel):
    method: Literal["PUT"]
    url: str
    headers: dict[str, str]
    expiresAt: datetime


class UploadResponse(BaseModel):
    objectId: UUID
    status: ObjectStatus
    upload: UploadDescription


class ObjectDescriptor(BaseModel):
    objectId: UUID
    mediaType: str
    sizeBytes: int
    sha256Base64: str
    fileName: str | None = Field(default=None, exclude_if=lambda value: value is None)
    asFile: bool = Field(default=False, exclude_if=lambda value: not value)
    microPreview: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @classmethod
    def from_stored(cls, stored: StoredObject) -> Self:
        intent = stored.intent
        return cls(
            objectId=stored.object_id,
            mediaType=intent.media_type,
            sizeBytes=intent.size_bytes,
            sha256Base64=intent.sha256_base64,
            fileName=intent.file_name,
            asFile=intent.as_file,
            microPreview=base64.b64encode(stored.micro_preview).decode("ascii")
            if stored.micro_preview
            else None,
        )


class FinalizeResponse(ObjectDescriptor):
    status: Literal["ready"] = Field(default="ready")


class ValidateUseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_id: Annotated[UUID, Field(alias="ownerId")]
    purpose: Purpose
    ids: Annotated[
        tuple[UUID, ...], Field(alias="objectIds", min_length=1, max_length=10)
    ]


class ReleaseUseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_id: Annotated[UUID, Field(alias="ownerId")]
    client_message_id: Annotated[UUID, Field(alias="clientMessageId")]
    ids: Annotated[
        tuple[UUID, ...], Field(alias="objectIds", min_length=1, max_length=10)
    ]


class DownloadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    purpose: Purpose
    variant: Variant = Variant.ORIGINAL


class DownloadResponse(BaseModel):
    url: str
    expiresAt: datetime


class BannerCropRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    width: float = Field(gt=0, le=1)
    height: float = Field(gt=0, le=1)


class BannerCropResponse(BaseModel):
    objectId: UUID
    posterId: UUID
    sourceObjectId: UUID


class ValidateProfileBannerRequest(BannerCropResponse):
    model_config = ConfigDict(extra="forbid")
    ownerId: UUID


class ValidateProfileBannerResponse(BaseModel):
    ready: Literal[True] = True
    crop: BannerCrop


Actor = Annotated[UUID, Depends(access_actor)]
Runtime = Annotated[StorageRuntime, Depends(get_runtime)]


@router.post("/uploads", response_model=UploadResponse)
def create_upload(
    body: UploadRequest,
    request_id: IdempotencyKey,
    owner: Actor,
    runtime: Runtime,
    response: Response,
) -> UploadResponse:
    response.headers["Cache-Control"] = "no-store"
    intent = UploadIntent.create(
        body.purpose,
        body.media_type,
        body.size_bytes,
        body.sha256_base64,
        file_name=body.file_name,
        as_file=body.as_file,
        banner_source_max_bytes=runtime.settings.banner_limits.max_bytes,
    )
    ticket = runtime.storage.create_upload(owner, request_id, intent)
    return UploadResponse(
        objectId=ticket.object.object_id,
        status=ticket.object.status,
        upload=UploadDescription(
            method="PUT",
            url=ticket.upload.url,
            headers=ticket.upload.headers,
            expiresAt=ticket.object.upload_expires_at,
        ),
    )


@router.post("/{object_id}/finalize", response_model=FinalizeResponse)
def finalize_upload(
    object_id: UUID,
    request_id: IdempotencyKey,
    owner: Actor,
    runtime: Runtime,
    response: Response,
) -> FinalizeResponse:
    response.headers["Cache-Control"] = "no-store"
    return FinalizeResponse.from_stored(
        runtime.storage.finalize(owner, object_id, request_id)
    )


@router.post("/{object_id}/profile-banner/crop")
def crop_profile_banner(
    object_id: UUID,
    body: BannerCropRequest,
    request_id: IdempotencyKey,
    owner: Actor,
    runtime: Runtime,
    response: Response,
) -> BannerCropResponse:
    response.headers["Cache-Control"] = "no-store"
    result = runtime.banners.crop(
        owner,
        object_id,
        request_id,
        BannerCrop(body.x, body.y, body.width, body.height),
    )
    return BannerCropResponse(
        objectId=result.object_id,
        posterId=result.poster_id,
        sourceObjectId=result.source_object_id,
    )


def authorize_service(
    runtime: Runtime,
    token: Annotated[str | None, Header(alias="X-Service-Token")] = None,
) -> None:
    if not token or not hmac.compare_digest(
        token.encode(), runtime.settings.service_token.encode()
    ):
        raise HTTPException(401, "service authentication required")


@internal.post("/validate-use", dependencies=[Depends(authorize_service)])
def validate_use(
    body: ValidateUseRequest,
    runtime: Runtime,
    client_message_id: Annotated[
        UUID | None, Header(alias="X-Client-Message-Id")
    ] = None,
) -> tuple[ObjectDescriptor, ...]:
    return tuple(
        ObjectDescriptor.from_stored(stored)
        for stored in runtime.storage.validate_use(
            body.owner_id, body.purpose, body.ids, client_message_id
        )
    )


@internal.post("/release-use", dependencies=[Depends(authorize_service)])
def release_use(body: ReleaseUseRequest, runtime: Runtime) -> None:
    runtime.storage.release_use(body.owner_id, body.ids, body.client_message_id)


@internal.post("/validate-profile-banner", dependencies=[Depends(authorize_service)])
def validate_profile_banner(
    body: ValidateProfileBannerRequest, runtime: Runtime
) -> ValidateProfileBannerResponse:
    crop = runtime.banners.validate(
        body.ownerId, body.sourceObjectId, body.objectId, body.posterId
    )
    return ValidateProfileBannerResponse(crop=crop)


@internal.post(
    "/{object_id}/download-ticket", dependencies=[Depends(authorize_service)]
)
def download_ticket(
    object_id: UUID,
    body: DownloadRequest,
    runtime: Runtime,
    response: Response,
) -> DownloadResponse:
    response.headers["Cache-Control"] = "no-store"
    ticket = runtime.storage.download(object_id, body.purpose, body.variant)
    return DownloadResponse(url=ticket.url, expiresAt=ticket.expires_at)
