"""Очередь генерации и готовность отдельных представлений вложения."""

import sqlalchemy as sa
from alembic import op

revision = "0003_media_variants"
down_revision = "0002_attachment_display"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "media_variants",
        sa.Column(
            "object_id",
            sa.Uuid(),
            sa.ForeignKey("stored_objects.object_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("thumbnail", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("preview", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint(
            "(next_attempt_at IS NULL) = (failed OR (thumbnail AND preview))",
            name="media_variants_terminal_state",
        ),
    )
    op.create_index(
        "ix_media_variants_due",
        "media_variants",
        ["version", "next_attempt_at", "object_id"],
        postgresql_where=sa.text("next_attempt_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("media_variants")
