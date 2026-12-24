"""Store the settings and counts of model tests."""

import sqlalchemy as sa
from alembic import op

revision = "6"
down_revision = "5"


def upgrade():
    op.create_table(
        "sn_model_tests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("batch_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("document", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sn_model_tests_owner_id", "sn_model_tests", ["owner_id"])
    op.create_index("ix_sn_model_tests_state", "sn_model_tests", ["state"])


def downgrade():
    op.drop_table("sn_model_tests")
