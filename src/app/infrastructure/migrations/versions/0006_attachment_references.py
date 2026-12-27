"""Ссылки только для вложений с полной историей использования."""

import sqlalchemy as sa
from alembic import op

revision = "0006_attachment_references"
down_revision = "0005_profile_banners"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Старые записи и INSERT старой версии остаются защищёнными от очистки.
    op.add_column(
        "stored_objects",
        sa.Column(
            "track_references", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
    )
    op.create_table(
        "attachment_references",
        sa.Column(
            "object_id",
            sa.Uuid(),
            sa.ForeignKey("stored_objects.object_id"),
            primary_key=True,
        ),
        sa.Column("client_message_id", sa.Uuid(), primary_key=True),
        sa.Column("released", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_table("attachment_references")
    op.drop_column("stored_objects", "track_references")
