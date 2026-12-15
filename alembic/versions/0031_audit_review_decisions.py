"""Append-only auditor decisions for ATR and RCA reviews.

Revision ID: 0031_audit_review_decisions
Revises: 0030_communication_groups
Create Date: 2026-12-01
"""

from alembic import op

from app.services.schema_helpers import create_missing_tables, drop_tables_if_empty

revision = "0031_audit_review_decisions"
down_revision = "0030_communication_groups"
branch_labels = None
depends_on = None

TABLES = ["audit_review_decisions"]


def upgrade_connection(conn) -> dict:
    return {"created": create_missing_tables(conn, TABLES)}


def downgrade_connection(conn) -> dict:
    return {"dropped": drop_tables_if_empty(conn, TABLES)}


def upgrade() -> None:
    upgrade_connection(op.get_bind())


def downgrade() -> None:
    downgrade_connection(op.get_bind())
