"""Add authenticator apps, passkeys, and an enforceable second-factor policy."""

import sqlalchemy as sa
from alembic import op

revision = "5"
down_revision = "4"


def upgrade():
    op.add_column(
        "sn_instance",
        sa.Column("second_factor_required", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "sn_totp_factors",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("sn_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("secret", sa.Text(), nullable=False),
        sa.Column("last_step", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_sn_totp_factors_user_id", "sn_totp_factors", ["user_id"])
    op.create_table(
        "sn_passkeys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("sn_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("credential_id", sa.String(1400), nullable=False, unique=True),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("sign_count", sa.Integer(), nullable=False),
        sa.Column("transports", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_sn_passkeys_user_id", "sn_passkeys", ["user_id"])
    op.create_table(
        "sn_auth_challenges",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("sn_users.id", ondelete="CASCADE")),
        sa.Column("value", sa.Text()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sn_auth_challenges_user_id", "sn_auth_challenges", ["user_id"])
    op.create_index("ix_sn_auth_challenges_expires_at", "sn_auth_challenges", ["expires_at"])


def downgrade():
    op.drop_table("sn_auth_challenges")
    op.drop_table("sn_passkeys")
    op.drop_table("sn_totp_factors")
    op.drop_column("sn_instance", "second_factor_required")
