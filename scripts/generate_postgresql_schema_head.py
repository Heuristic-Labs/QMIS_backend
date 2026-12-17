"""Regenerate backend/schema/postgresql_schema_head.sql from SQLAlchemy models.

Writes DDL for an empty PostgreSQL bootstrap at the current Alembic head,
plus schema_manifest.json. Does not connect to a live database.

  python scripts/generate_postgresql_schema_head.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

HEAD_REVISION = "0033_temp_credential_expiry"
OUT_SQL = BACKEND_ROOT / "schema" / "postgresql_schema_head.sql"
OUT_MANIFEST = BACKEND_ROOT / "schema" / "schema_manifest.json"


def main() -> int:
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable

    # Import all models so Base.metadata is complete.
    import app.models  # noqa: F401
    from app.models.base import Base

    script = ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))
    heads = script.get_heads()
    if heads != [HEAD_REVISION]:
        # Still generate, but stamp whatever the repo head actually is.
        head = heads[0] if len(heads) == 1 else ",".join(heads)
        print(f"NOTE: expected {HEAD_REVISION}, alembic heads={heads}; stamping {head}")
    else:
        head = HEAD_REVISION

    dialect = postgresql.dialect()
    tables = list(Base.metadata.sorted_tables)
    lines: list[str] = [
        "-- QMIS ERP PostgreSQL deployment schema",
        "-- Generated from SQLAlchemy Base.metadata (application models).",
        f"-- Compatible with Alembic head intent: {head}",
        "-- DO NOT put secrets in this file.",
        "-- Apply to an EMPTY database as the app role (or migrate via Alembic after bootstrap).",
        "--",
        "-- Recommended empty-DB bootstrap order:",
        "--   1) psql -f postgresql_schema_head.sql",
        f"--   2) alembic stamp {head}   # if using Alembic thereafter",
        "-- OR keep using Alembic once a true baseline migration exists.",
        "",
        "BEGIN;",
        "",
        "CREATE TABLE IF NOT EXISTS alembic_version (",
        "    version_num VARCHAR(32) NOT NULL,",
        "    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)",
        ");",
        "",
    ]

    for table in tables:
        ddl = str(CreateTable(table).compile(dialect=dialect)).strip()
        # Prefer IF NOT EXISTS for empty bootstrap safety.
        ddl = ddl.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1)
        lines.append(ddl)
        lines.append(";")
        lines.append("")
        for index in table.indexes:
            idx_ddl = str(CreateIndex(index).compile(dialect=dialect)).strip()
            idx_ddl = idx_ddl.replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS ", 1)
            idx_ddl = idx_ddl.replace("CREATE UNIQUE INDEX ", "CREATE UNIQUE INDEX IF NOT EXISTS ", 1)
            lines.append(idx_ddl + ";")
            lines.append("")

    lines.append(
        f"INSERT INTO alembic_version (version_num) VALUES ('{head}')\n"
        "ON CONFLICT (version_num) DO NOTHING;"
    )
    lines.append("")
    lines.append("COMMIT;")
    lines.append("")

    OUT_SQL.parent.mkdir(parents=True, exist_ok=True)
    OUT_SQL.write_text("\n".join(lines), encoding="utf-8")

    manifest = {
        "alembic_head": head,
        "dialect": "postgresql",
        "table_count": len(tables),
        "tables": [t.name for t in tables],
        "sql_file": "backend/schema/postgresql_schema_head.sql",
    }
    OUT_MANIFEST.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    print(f"Wrote {OUT_SQL} ({len(tables)} tables, head={head})")
    print(f"Wrote {OUT_MANIFEST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
