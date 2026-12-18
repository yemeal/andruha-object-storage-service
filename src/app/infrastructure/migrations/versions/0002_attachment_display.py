"""Имя вложения и режим показа оригинала в переписке."""

import sqlalchemy as sa
from alembic import op

revision = "0002_attachment_display"
down_revision = "0001_stored_objects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("stored_objects", sa.Column("file_name", sa.String(255)))
    op.add_column(
        "stored_objects",
        sa.Column("as_file", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("stored_objects", "as_file")
    op.drop_column("stored_objects", "file_name")
