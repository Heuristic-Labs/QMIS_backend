"""Temporary credential expiry: users.temp_password_expires_at.

Revision ID: 0033_temp_credential_expiry
Revises: 0032_essl_device_requests
Create Date: 2026-12-17

Additive and nullable: existing rows keep NULL (= no expiry), so applying this migration changes
no account's ability to sign in. Expiry is only stamped when a credential is (re)issued.
"""

import sqlalchemy as sa
from alembic import op

revision = "0033_temp_credential_expiry"
down_revision = "0032_essl_device_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "users" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("users")}
    if "temp_password_expires_at" not in cols:
        op.add_column("users", sa.Column("temp_password_expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    if "users" not in inspector.get_table_names():
        return
    cols = {c["name"] for c in inspector.get_columns("users")}
    if "temp_password_expires_at" in cols:
        op.drop_column("users", "temp_password_expires_at")
