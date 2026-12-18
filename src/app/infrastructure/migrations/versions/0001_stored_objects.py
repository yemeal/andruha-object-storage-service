"""Таблицы объектов и идемпотентной финализации."""

import sqlalchemy as sa
from alembic import op

revision = "0001_stored_objects"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Ранние установки M5 уже могли создать эти таблицы и индексы с той же схемой.
    op.create_table(
        "stored_objects",
        sa.Column("object_id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("upload_request_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("upload_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cleanup_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rejection", sa.Text()),
        sa.CheckConstraint(
            "purpose IN ('avatar', 'message_attachment')",
            name="stored_objects_purpose_check",
        ),
        sa.CheckConstraint("size_bytes > 0", name="stored_objects_size_bytes_check"),
        sa.CheckConstraint(
            "octet_length(sha256) = 32", name="stored_objects_sha256_check"
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'rejected', 'expired', 'deleted')",
            name="stored_objects_status_check",
        ),
        sa.UniqueConstraint(
            "owner_id",
            "upload_request_id",
            name="stored_objects_owner_id_upload_request_id_key",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "ix_stored_objects_owner_created",
        "stored_objects",
        ["owner_id", sa.text("created_at DESC")],
        if_not_exists=True,
    )
    op.create_index(
        "ix_stored_objects_cleanup",
        "stored_objects",
        ["cleanup_after", "object_id"],
        postgresql_where=sa.text("status IN ('pending', 'rejected', 'expired')"),
        if_not_exists=True,
    )
    op.create_table(
        "object_finalizations",
        sa.Column("owner_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "object_id",
            sa.Uuid(),
            sa.ForeignKey("stored_objects.object_id"),
            nullable=False,
        ),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("object_finalizations")
    op.drop_table("stored_objects")
