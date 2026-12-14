"""Store ONVIF connection metadata for classroom cameras."""

import sqlalchemy as sa
from alembic import op

revision = "20261215_0013"
down_revision = "20261115_0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("classroom_cameras", sa.Column("onvif", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("classroom_cameras", "onvif")
