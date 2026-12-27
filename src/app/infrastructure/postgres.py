"""Хранит метаданные и связывает ключ запроса с upload ticket."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

import psycopg
from psycopg import Connection
from psycopg.conninfo import make_conninfo
from psycopg.rows import class_row

from app.application.services.banners import BannerReservation
from app.application.services.variants import VariantJob
from app.core.storage import PostgresStorageSettings
from app.domain.banners import BannerCrop
from app.domain.storage import (
    VARIANT_VERSION,
    MediaVariants,
    ObjectStatus,
    Purpose,
    StorageError,
    StoredObject,
    UploadIntent,
    Variant,
)

OBJECT_COLUMNS = (
    "object_id, owner_id, purpose, media_type, size_bytes, sha256, status, "
    "created_at, upload_expires_at, rejection, file_name, as_file, micro_preview"
)
VARIANT_COLUMNS = "thumbnail, preview, failed, attempts"


def _enqueue(conn: Connection[tuple], object_id: UUID, now: datetime) -> None:
    conn.execute(
        "INSERT INTO media_variants (object_id, version, next_attempt_at) "
        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
        (object_id, VARIANT_VERSION, now),
    )


class PostgresObjects:
    def __init__(self, settings: PostgresStorageSettings) -> None:
        self._conninfo = make_conninfo(
            host=settings.host,
            port=settings.port,
            dbname=settings.database,
            user=settings.user,
            password=settings.password,
            connect_timeout=3,
            options="-c statement_timeout=4000",
        )

    def _connect(self) -> Connection[tuple]:
        return psycopg.connect(self._conninfo)

    @contextmanager
    def _transaction(self) -> Iterator[Connection[tuple]]:
        try:
            with self._connect() as conn:
                yield conn
        except psycopg.Error as error:
            raise StorageError("backend_unavailable") from error

    def ready(self) -> bool:
        try:
            with self._connect() as conn:
                conn.execute(
                    "SELECT file_name, as_file, micro_preview, track_references FROM stored_objects LIMIT 0"
                )
                conn.execute(
                    "SELECT client_message_id, released FROM attachment_references LIMIT 0"
                )
                conn.execute("SELECT thumbnail, preview FROM media_variants LIMIT 0")
                conn.execute(
                    "SELECT source_id, banner_id, poster_id FROM profile_banner_crops LIMIT 0"
                )
                return True
        except psycopg.Error:
            return False

    def reserve(
        self,
        candidate: StoredObject,
        request_id: UUID,
        hourly_limit: int,
        cleanup_grace: timedelta,
    ) -> StoredObject:
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            # Сериализуем выдачу билетов одного владельца вместе с проверкой квоты.
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (str(candidate.owner_id),),
            )
            cursor.execute(
                f"SELECT {OBJECT_COLUMNS} FROM stored_objects WHERE owner_id = %s AND upload_request_id = %s",
                (candidate.owner_id, request_id),
            )
            row = cursor.fetchone()
            if row is not None:
                return row.object()
            limited = conn.execute(
                "SELECT 1 FROM stored_objects WHERE owner_id = %s AND created_at > %s "
                "ORDER BY created_at DESC OFFSET %s LIMIT 1",
                (
                    candidate.owner_id,
                    candidate.created_at - timedelta(hours=1),
                    hourly_limit - 1,
                ),
            ).fetchone()
            if limited is not None:
                raise StorageError("upload_limit_reached")
            conn.execute(
                "INSERT INTO stored_objects (object_id, owner_id, upload_request_id, purpose, "
                "media_type, size_bytes, sha256, status, created_at, upload_expires_at, cleanup_after, "
                "file_name, as_file, track_references) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    candidate.object_id,
                    candidate.owner_id,
                    request_id,
                    candidate.intent.purpose.value,
                    candidate.intent.media_type,
                    candidate.intent.size_bytes,
                    candidate.intent.sha256,
                    candidate.status.value,
                    candidate.created_at,
                    candidate.upload_expires_at,
                    candidate.upload_expires_at + cleanup_grace,
                    candidate.intent.file_name,
                    candidate.intent.as_file,
                    candidate.intent.purpose is Purpose.ATTACHMENT,
                ),
            )
            return candidate

    def begin_finalization(
        self, owner_id: UUID, object_id: UUID, request_id: UUID
    ) -> StoredObject:
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            cursor.execute(
                f"SELECT {OBJECT_COLUMNS} FROM stored_objects WHERE object_id = %s AND owner_id = %s",
                (object_id, owner_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise StorageError("object_not_found")
            conn.execute(
                "INSERT INTO object_finalizations (owner_id, request_id, object_id) "
                "VALUES (%s, %s, %s) ON CONFLICT (owner_id, request_id) DO NOTHING",
                (owner_id, request_id, object_id),
            )
            binding = conn.execute(
                "SELECT object_id FROM object_finalizations WHERE owner_id = %s AND request_id = %s",
                (owner_id, request_id),
            ).fetchone()
            if binding != (object_id,):
                raise StorageError("idempotency_conflict")
            return row.object()

    def record_inspection(
        self,
        object_id: UUID,
        now: datetime,
        rejection: str | None,
        *,
        micro_preview: bytes | None = None,
    ) -> StoredObject:
        status = ObjectStatus.READY if rejection is None else ObjectStatus.REJECTED
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            cursor.execute(
                "UPDATE stored_objects SET status = %s, rejection = %s, micro_preview = %s "
                "WHERE object_id = %s AND status = 'pending' AND upload_expires_at > %s "
                f"RETURNING {OBJECT_COLUMNS}",
                (status.value, rejection, micro_preview, object_id, now),
            )
            row = cursor.fetchone()
            if row is not None:
                stored = row.object()
                if stored.status is ObjectStatus.READY and stored.intent.needs_variants:
                    _enqueue(conn, object_id, now)
                return stored
            cursor.execute(
                f"SELECT {OBJECT_COLUMNS} FROM stored_objects WHERE object_id = %s",
                (object_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise StorageError("object_not_found")
            return row.object()

    def lookup(self, ids: tuple[UUID, ...]) -> dict[UUID, StoredObject]:
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            cursor.execute(
                f"SELECT {OBJECT_COLUMNS}, {VARIANT_COLUMNS} FROM stored_objects "
                "LEFT JOIN (SELECT * FROM media_variants WHERE version = %s) variants "
                "USING (object_id) WHERE object_id = ANY(%s)",
                (VARIANT_VERSION, list(ids)),
            )
            return {row.object_id: row.object() for row in cursor.fetchall()}

    def retain_attachments(
        self, owner_id: UUID, ids: tuple[UUID, ...], client_message_id: UUID | None
    ) -> dict[UUID, StoredObject]:
        """Проверка всего альбома и регистрация ссылок под одной блокировкой."""
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            cursor.execute(
                f"SELECT {OBJECT_COLUMNS}, {VARIANT_COLUMNS} FROM stored_objects "
                "LEFT JOIN (SELECT * FROM media_variants WHERE version = %s) variants "
                "USING (object_id) WHERE object_id = ANY(%s) AND owner_id = %s "
                "AND purpose = 'message_attachment' AND status = 'ready' "
                "ORDER BY object_id FOR UPDATE OF stored_objects",
                (VARIANT_VERSION, list(ids), owner_id),
            )
            found = {row.object_id: row.object() for row in cursor.fetchall()}
            if len(found) != len(set(ids)):
                raise StorageError("object_not_found")
            if client_message_id is None:
                # У старого клиента нет ключа отправки. Полноту ссылок доказать нельзя.
                conn.execute(
                    "UPDATE stored_objects SET track_references=false "
                    "WHERE object_id=ANY(%s) AND track_references",
                    (list(ids),),
                )
            else:
                if conn.execute(
                    "SELECT 1 FROM attachment_references WHERE object_id=ANY(%s) "
                    "AND client_message_id=%s AND released LIMIT 1",
                    (list(ids), client_message_id),
                ).fetchone():
                    raise StorageError("object_not_found")
                conn.execute(
                    "INSERT INTO attachment_references (object_id, client_message_id) "
                    "SELECT object_id, %s FROM stored_objects WHERE object_id=ANY(%s) "
                    "AND track_references ON CONFLICT DO NOTHING",
                    (client_message_id, list(ids)),
                )
            return found

    def release_attachments(
        self,
        owner_id: UUID,
        ids: tuple[UUID, ...],
        client_message_id: UUID,
        now: datetime,
    ) -> None:
        with self._transaction() as conn:
            # Тот же порядок блокировок, что при отправке. Чужие и старые файлы неизменны.
            rows = conn.execute(
                "SELECT object_id FROM stored_objects WHERE object_id=ANY(%s) "
                "AND owner_id=%s AND purpose='message_attachment' AND status='ready' "
                "AND track_references ORDER BY object_id FOR UPDATE",
                (list(ids), owner_id),
            ).fetchall()
            if not rows:
                return
            released = conn.execute(
                "UPDATE attachment_references SET released=true WHERE object_id=ANY(%s) "
                "AND client_message_id=%s AND NOT released RETURNING object_id",
                ([row[0] for row in rows], client_message_id),
            ).fetchall()
            if not released:
                return
            # DELETE RETURNING учитывает и аренду, которую генератор получил
            # параллельно с удалением. Ждём окончания этой аренды и срока PUT.
            conn.execute(
                """
                WITH unreferenced AS (
                    SELECT object_id FROM stored_objects o
                    WHERE object_id = ANY(%s) AND NOT EXISTS (
                        SELECT 1 FROM attachment_references r
                        WHERE r.object_id = o.object_id AND NOT r.released
                    )
                ), cancelled AS (
                    DELETE FROM media_variants WHERE object_id IN (SELECT object_id FROM unreferenced)
                    RETURNING object_id, next_attempt_at
                )
                UPDATE stored_objects o SET status = 'expired', micro_preview = NULL,
                    cleanup_after = GREATEST(cleanup_after, %s, (
                        SELECT max(next_attempt_at) FROM cancelled WHERE object_id = o.object_id
                    ))
                WHERE object_id IN (SELECT object_id FROM unreferenced)
                """,
                ([row[0] for row in released], now),
            )

    def _find_banner_crop(
        self, conn: Connection[tuple], owner: UUID, request: UUID, *, lock: bool = False
    ) -> BannerReservation | None:
        binding = conn.execute(
            "SELECT source_id, banner_id, poster_id, crop_x, crop_y, crop_width, crop_height "
            "FROM profile_banner_crops WHERE owner_id=%s AND request_id=%s"
            + (" FOR UPDATE" if lock else ""),
            (owner, request),
        ).fetchone()
        if binding is None:
            return None
        source_id, banner_id, poster_id, x, y, width, height = binding
        with conn.cursor(row_factory=class_row(_Row)) as cursor:
            cursor.execute(
                f"SELECT {OBJECT_COLUMNS} FROM stored_objects WHERE object_id = ANY(%s) ORDER BY object_id"
                + (" FOR UPDATE" if lock else ""),
                ([banner_id, poster_id],),
            )
            objects = {row.object_id: row.object() for row in cursor.fetchall()}
        if banner_id not in objects or poster_id not in objects:
            raise StorageError("backend_unavailable")
        return BannerReservation(
            source_id,
            BannerCrop(x, y, width, height),
            objects[banner_id],
            objects[poster_id],
        )

    def find_banner_crop(self, owner: UUID, request: UUID) -> BannerReservation | None:
        with self._transaction() as conn:
            return self._find_banner_crop(conn, owner, request)

    def reserve_banner_crop(
        self,
        owner: UUID,
        request: UUID,
        candidate: BannerReservation,
        hourly_limit: int,
        cleanup_grace: timedelta,
    ) -> BannerReservation:
        with self._transaction() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (str(owner),)
            )
            existing = self._find_banner_crop(conn, owner, request)
            if existing is not None:
                return existing
            count = conn.execute(
                "SELECT count(*) FROM stored_objects WHERE owner_id=%s AND created_at>%s",
                (owner, candidate.banner.created_at - timedelta(hours=1)),
            ).fetchone()
            outputs = {
                item.object_id: item for item in (candidate.banner, candidate.poster)
            }
            if count is None or count[0] + len(outputs) > hourly_limit:
                raise StorageError("upload_limit_reached")
            for stored in outputs.values():
                conn.execute(
                    "INSERT INTO stored_objects (object_id,owner_id,upload_request_id,purpose,media_type,size_bytes,sha256,status,created_at,upload_expires_at,cleanup_after,file_name,as_file) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL,false)",
                    (
                        stored.object_id,
                        owner,
                        stored.object_id,
                        stored.intent.purpose.value,
                        stored.intent.media_type,
                        stored.intent.size_bytes,
                        stored.intent.sha256,
                        stored.status.value,
                        stored.created_at,
                        stored.upload_expires_at,
                        stored.upload_expires_at + cleanup_grace,
                    ),
                )
            crop = candidate.crop
            conn.execute(
                "INSERT INTO profile_banner_crops(owner_id,request_id,source_id,banner_id,poster_id,crop_x,crop_y,crop_width,crop_height) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    owner,
                    request,
                    candidate.source_id,
                    candidate.banner.object_id,
                    candidate.poster.object_id,
                    crop.x,
                    crop.y,
                    crop.width,
                    crop.height,
                ),
            )
            return candidate

    def complete_banner_crop(
        self, owner: UUID, request: UUID, now: datetime
    ) -> BannerReservation:
        with self._transaction() as conn:
            existing = self._find_banner_crop(conn, owner, request, lock=True)
            if existing is None:
                raise StorageError("object_not_found")
            if existing.ready:
                return existing
            if any(
                stored.status is not ObjectStatus.PENDING
                or stored.upload_expires_at <= now
                for stored in (existing.banner, existing.poster)
            ):
                return existing
            conn.execute(
                "UPDATE stored_objects SET status='ready' WHERE object_id=ANY(%s)",
                ([existing.banner.object_id, existing.poster.object_id],),
            )
            result = self._find_banner_crop(conn, owner, request)
            if result is None:
                raise StorageError("backend_unavailable")
            return result

    def validate_banner_crop(
        self, owner: UUID, source_id: UUID, object_id: UUID, poster_id: UUID
    ) -> BannerCrop | None:
        with self._transaction() as conn:
            row = conn.execute(
                """
                SELECT c.crop_x, c.crop_y, c.crop_width, c.crop_height FROM profile_banner_crops c
                JOIN stored_objects s ON s.object_id=c.source_id AND s.owner_id=c.owner_id AND s.status='ready' AND s.purpose='profile_banner_source'
                JOIN stored_objects b ON b.object_id=c.banner_id AND b.owner_id=c.owner_id AND b.status='ready' AND b.purpose='profile_banner'
                JOIN stored_objects p ON p.object_id=c.poster_id AND p.owner_id=c.owner_id AND p.status='ready' AND p.purpose='profile_banner'
                WHERE c.owner_id=%s AND c.source_id=%s AND c.banner_id=%s AND c.poster_id=%s
            """,
                (owner, source_id, object_id, poster_id),
            ).fetchone()
            return BannerCrop(*row) if row is not None else None

    def enqueue_variant(self, object_id: UUID, now: datetime) -> None:
        with self._transaction() as conn:
            # За время между запросом билета и постановкой задания объект могли удалить.
            if not conn.execute(
                "SELECT 1 FROM stored_objects WHERE object_id=%s AND status='ready' FOR UPDATE",
                (object_id,),
            ).fetchone():
                raise StorageError("object_not_found")
            _enqueue(conn, object_id, now)

    def claim_variant(self, now: datetime, lease: timedelta) -> VariantJob | None:
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            cursor.execute(
                "WITH claimed AS ("
                "UPDATE media_variants SET next_attempt_at = %s, attempts = attempts + 1 "
                "WHERE version = %s AND object_id = ("
                "SELECT object_id FROM media_variants WHERE version = %s "
                "AND next_attempt_at <= %s ORDER BY next_attempt_at, object_id "
                "LIMIT 1 FOR UPDATE SKIP LOCKED) "
                f"RETURNING object_id, {VARIANT_COLUMNS}) "
                f"SELECT {OBJECT_COLUMNS}, {VARIANT_COLUMNS} FROM stored_objects "
                "JOIN claimed USING (object_id) WHERE status = 'ready'",
                (now + lease, VARIANT_VERSION, VARIANT_VERSION, now),
            )
            row = cursor.fetchone()
            return VariantJob(row.object(), row.attempts) if row is not None else None

    def publish_variant(self, job: VariantJob, variant: Variant) -> None:
        thumbnail = variant is Variant.THUMBNAIL
        preview = variant is Variant.PREVIEW
        with self._transaction() as conn:
            conn.execute(
                "UPDATE media_variants SET thumbnail = thumbnail OR %s, preview = preview OR %s, "
                "next_attempt_at = CASE WHEN (thumbnail OR %s) AND (preview OR %s) "
                "THEN NULL ELSE next_attempt_at END "
                "WHERE object_id = %s AND version = %s AND attempts = %s",
                (
                    thumbnail,
                    preview,
                    thumbnail,
                    preview,
                    job.stored.object_id,
                    VARIANT_VERSION,
                    job.attempt,
                ),
            )

    def fail_variant(self, job: VariantJob, retry_at: datetime | None) -> None:
        with self._transaction() as conn:
            conn.execute(
                "UPDATE media_variants SET failed = %s, next_attempt_at = %s "
                "WHERE object_id = %s AND version = %s AND attempts = %s",
                (
                    retry_at is None,
                    retry_at,
                    job.stored.object_id,
                    VARIANT_VERSION,
                    job.attempt,
                ),
            )

    def claim_cleanup(
        self, now: datetime, batch_size: int, lease: timedelta
    ) -> tuple[StoredObject, ...]:
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            cursor.execute(
                "UPDATE stored_objects SET status = CASE WHEN status = 'pending' THEN 'expired' ELSE status END, "
                "cleanup_after = %s WHERE object_id IN (SELECT object_id FROM stored_objects "
                "WHERE status IN ('pending', 'rejected', 'expired') AND cleanup_after <= %s "
                "ORDER BY cleanup_after, object_id LIMIT %s FOR UPDATE SKIP LOCKED) "
                f"RETURNING {OBJECT_COLUMNS}",
                (now + lease, now, batch_size),
            )
            return tuple(row.object() for row in cursor.fetchall())

    def complete_cleanup(self, object_id: UUID) -> None:
        with self._transaction() as conn:
            conn.execute(
                "UPDATE stored_objects SET status = 'deleted' WHERE object_id = %s "
                "AND status IN ('expired', 'rejected')",
                (object_id,),
            )


@dataclass(frozen=True, slots=True)
class _Row:
    object_id: UUID
    owner_id: UUID
    purpose: str
    media_type: str
    size_bytes: int
    sha256: bytes
    status: str
    created_at: datetime
    upload_expires_at: datetime
    rejection: str | None
    file_name: str | None
    as_file: bool
    micro_preview: bytes | None = None
    thumbnail: bool | None = None
    preview: bool | None = None
    failed: bool | None = None
    attempts: int = 0

    def object(self) -> StoredObject:
        variants = None
        if (
            self.thumbnail is not None
            and self.preview is not None
            and self.failed is not None
        ):
            variants = MediaVariants(self.thumbnail, self.preview, self.failed)
        return StoredObject(
            self.object_id,
            self.owner_id,
            UploadIntent(
                Purpose(self.purpose),
                self.media_type,
                self.size_bytes,
                self.sha256,
                self.file_name,
                self.as_file,
            ),
            ObjectStatus(self.status),
            self.created_at,
            self.upload_expires_at,
            self.rejection,
            variants,
            self.micro_preview,
        )
