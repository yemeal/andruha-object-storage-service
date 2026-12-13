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

from app.core.storage import PostgresStorageSettings
from app.domain.storage import (
    ObjectStatus,
    Purpose,
    StorageError,
    StoredObject,
    UploadIntent,
)

OBJECT_COLUMNS = (
    "object_id, owner_id, purpose, media_type, size_bytes, sha256, status, "
    "created_at, upload_expires_at, rejection, file_name, as_file"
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
                conn.execute("SELECT file_name, as_file FROM stored_objects LIMIT 0")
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
                "file_name, as_file) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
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
        self, object_id: UUID, now: datetime, rejection: str | None
    ) -> StoredObject:
        status = ObjectStatus.READY if rejection is None else ObjectStatus.REJECTED
        with (
            self._transaction() as conn,
            conn.cursor(row_factory=class_row(_Row)) as cursor,
        ):
            cursor.execute(
                "UPDATE stored_objects SET status = %s, rejection = %s "
                "WHERE object_id = %s AND status = 'pending' AND upload_expires_at > %s "
                f"RETURNING {OBJECT_COLUMNS}",
                (status.value, rejection, object_id, now),
            )
            row = cursor.fetchone()
            if row is None:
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
                f"SELECT {OBJECT_COLUMNS} FROM stored_objects WHERE object_id = ANY(%s)",
                (list(ids),),
            )
            return {row.object_id: row.object() for row in cursor.fetchall()}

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

    def object(self) -> StoredObject:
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
        )
