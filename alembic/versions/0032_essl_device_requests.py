"""Raw eSSL/ZKTeco /iclock device request log (pilot debugging, 14-day retention).

Revision ID: 0032_essl_device_requests
Revises: 0031_audit_review_decisions
Create Date: 2026-12-14
"""

from alembic import op

from app.services.schema_helpers import create_missing_tables, drop_tables_if_empty

revision = "0032_essl_device_requests"
down_revision = "0031_audit_review_decisions"
branch_labels = None
depends_on = None

TABLES = ["essl_device_requests"]


def upgrade_connection(conn) -> dict:
    return {"created": create_missing_tables(conn, TABLES)}


def downgrade_connection(conn) -> dict:
    return {"dropped": drop_tables_if_empty(conn, TABLES)}


def upgrade() -> None:
    upgrade_connection(op.get_bind())


def downgrade() -> None:
    downgrade_connection(op.get_bind())
