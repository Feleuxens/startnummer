"""Store an encrypted Leafshutter connection per administrator."""

import sqlalchemy as sa
from alembic import op

revision = "4"
down_revision = "3"


def upgrade():
    op.create_table(
        "sn_leafshutter_integrations",
        sa.Column("owner_id", sa.Uuid(), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("credentials", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("sn_leafshutter_integrations")
