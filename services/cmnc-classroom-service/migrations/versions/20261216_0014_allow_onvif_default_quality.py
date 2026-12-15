"""Allow an ONVIF intermediate stream to be the default quality."""

from alembic import op

revision = "20261216_0014"
down_revision = "20261215_0013"
branch_labels = None
depends_on = None

CONSTRAINT = "ck_classroom_cameras_default_quality"
LEGACY_QUALITY = "default_quality IN ('main', 'sub')"


def upgrade() -> None:
    with op.batch_alter_table("classroom_cameras") as table:
        table.drop_constraint(CONSTRAINT, type_="check")
        table.create_check_constraint(
            CONSTRAINT,
            LEGACY_QUALITY + " OR (length(default_quality) = 16 AND substr(default_quality, 1, 4) = 'mid_')",
        )


def downgrade() -> None:
    op.execute(
        "UPDATE classroom_cameras SET default_quality = "
        "CASE WHEN rtsp_sub_stream IS NOT NULL THEN 'sub' ELSE 'main' END "
        "WHERE default_quality NOT IN ('main', 'sub')"
    )
    with op.batch_alter_table("classroom_cameras") as table:
        table.drop_constraint(CONSTRAINT, type_="check")
        table.create_check_constraint(CONSTRAINT, LEGACY_QUALITY)
