"""Ограниченное встроенное микропревью в метаданных объекта."""

import sqlalchemy as sa
from alembic import op

revision = "0004_micro_preview"
down_revision = "0003_media_variants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("stored_objects", sa.Column("micro_preview", sa.LargeBinary()))
    op.create_check_constraint(
        "stored_objects_micro_preview_size",
        "stored_objects",
        "micro_preview IS NULL OR (octet_length(micro_preview) BETWEEN 13 AND 512 "
        "AND purpose = 'message_attachment' AND NOT as_file)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "stored_objects_micro_preview_size", "stored_objects", type_="check"
    )
    op.drop_column("stored_objects", "micro_preview")
