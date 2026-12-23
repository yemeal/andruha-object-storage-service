"""Назначения исходника и кадра личного баннера."""

import sqlalchemy as sa
from alembic import op

revision = "0005_profile_banners"
down_revision = "0004_micro_preview"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("stored_objects_purpose_check", "stored_objects", type_="check")
    op.create_check_constraint(
        "stored_objects_purpose_check",
        "stored_objects",
        "purpose IN ('avatar','message_attachment','profile_banner_source','profile_banner')",
    )
    op.create_table(
        "profile_banner_crops",
        sa.Column("owner_id", sa.Uuid(), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column(
            "source_id",
            sa.Uuid(),
            sa.ForeignKey("stored_objects.object_id"),
            nullable=False,
        ),
        sa.Column(
            "banner_id",
            sa.Uuid(),
            sa.ForeignKey("stored_objects.object_id"),
            unique=True,
            nullable=False,
        ),
        sa.Column(
            "poster_id",
            sa.Uuid(),
            sa.ForeignKey("stored_objects.object_id"),
            unique=True,
            nullable=False,
        ),
        sa.Column("crop_x", sa.Double(), nullable=False),
        sa.Column("crop_y", sa.Double(), nullable=False),
        sa.Column("crop_width", sa.Double(), nullable=False),
        sa.Column("crop_height", sa.Double(), nullable=False),
        sa.CheckConstraint(
            "crop_x >= 0 AND crop_y >= 0 AND crop_width > 0 AND crop_height > 0 AND crop_x+crop_width <= 1.000000001 AND crop_y+crop_height <= 1.000000001",
            name="profile_banner_crop_bounds",
        ),
    )


def downgrade() -> None:
    # Новые записи должны сохраниться при откате приложения. Миграция назад
    # допустима только до появления объектов с новыми назначениями.
    op.drop_table("profile_banner_crops")
    op.drop_constraint("stored_objects_purpose_check", "stored_objects", type_="check")
    op.create_check_constraint(
        "stored_objects_purpose_check",
        "stored_objects",
        "purpose IN ('avatar','message_attachment')",
    )
