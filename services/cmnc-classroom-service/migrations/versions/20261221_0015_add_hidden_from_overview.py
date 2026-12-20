"""Allow devices to be hidden from the overview."""

from alembic import op
import sqlalchemy as sa

revision = "20261221_0015"
down_revision = "20261216_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "devices",
        sa.Column("hidden_from_overview", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("devices", "hidden_from_overview")
