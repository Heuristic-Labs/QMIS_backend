"""Ensure calendar_events timed-event columns exist (Alembic 0019)."""

from __future__ import annotations

from sqlalchemy import inspect, text

from app.core.database import engine


def ensure_calendar_schema() -> None:
    """Best-effort add ``all_day`` / ``start_time`` / ``end_time`` when create_all cannot alter.

    Matches Alembic ``0019_calendar_event_times``. Never raises — a missing column
    otherwise makes every GET /calendar return HTTP 500.
    """
    try:
        inspector = inspect(engine)
        if not inspector.has_table("calendar_events"):
            return
        cols = {c["name"] for c in inspector.get_columns("calendar_events")}
        statements: list[str] = []
        if "all_day" not in cols:
            if engine.dialect.name == "postgresql":
                statements.append(
                    "ALTER TABLE calendar_events ADD COLUMN all_day BOOLEAN NOT NULL DEFAULT TRUE"
                )
            else:
                statements.append(
                    "ALTER TABLE calendar_events ADD COLUMN all_day BOOLEAN NOT NULL DEFAULT 1"
                )
        if "start_time" not in cols:
            statements.append("ALTER TABLE calendar_events ADD COLUMN start_time VARCHAR(5)")
        if "end_time" not in cols:
            statements.append("ALTER TABLE calendar_events ADD COLUMN end_time VARCHAR(5)")
        if not statements:
            return
        with engine.begin() as conn:
            if engine.dialect.name == "postgresql":
                conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            for sql in statements:
                conn.execute(text(sql))
    except Exception:
        pass
