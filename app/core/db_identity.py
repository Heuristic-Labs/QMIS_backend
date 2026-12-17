"""Database identity guard for tests (pytest, Playwright E2E runner, ad-hoc validation scripts).

Tests write synthetic rows. They must never run against the original staging database, the sanitized
production candidate, or any AWS database. A target is accepted only when it is clearly disposable:

* SQLite (in-memory or a file), or
* a local PostgreSQL database whose name contains ``_clone`` or starts with ``qmis_erp_test_``.

Anything on the protected list, any ``amazonaws.com`` host and the SSM tunnel port (15432) is refused even
if its name would otherwise look disposable.
"""

from __future__ import annotations

import sys

from sqlalchemy.engine import make_url

PROTECTED_DATABASES = frozenset(
    {
        "qmis_erp_staging",
        "qmis_erp_production_candidate",
        "qmis_erp_production_candidate_v2",
        "qmis_erp",
        "qmis_erp_uat",
        "qmis_academic_browser",
        "postgres",
    }
)
TUNNEL_PORTS = frozenset({15432})


class UnsafeTestDatabaseError(RuntimeError):
    """Raised when a test run targets a database that must be preserved."""


def describe(url: str) -> str:
    """Safe, credential-free description of a database URL."""
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        return f"sqlite:{parsed.database or ':memory:'}"
    return f"{parsed.get_backend_name()}://{parsed.host}:{parsed.port or 5432}/{parsed.database}"


def assert_safe_test_database(url: str) -> str:
    """Return a credential-free description if ``url`` is disposable, otherwise raise."""
    parsed = make_url(url)
    if parsed.get_backend_name() == "sqlite":
        return describe(url)
    host = (parsed.host or "").lower()
    name = (parsed.database or "").lower()
    where = describe(url)
    if host.endswith("amazonaws.com") or "rds." in host:
        raise UnsafeTestDatabaseError(f"REFUSING to test against an AWS database: {where}")
    if parsed.port in TUNNEL_PORTS:
        raise UnsafeTestDatabaseError(f"REFUSING to test through the AWS tunnel port: {where}")
    if name in PROTECTED_DATABASES:
        raise UnsafeTestDatabaseError(f"REFUSING to test against protected database '{name}': {where}")
    if "_clone" not in name and not name.startswith("qmis_erp_test_"):
        raise UnsafeTestDatabaseError(
            f"REFUSING unknown database '{name}': test targets must be SQLite, contain '_clone' or start "
            f"with 'qmis_erp_test_': {where}"
        )
    return where


def main() -> int:
    """CLI: python -m app.core.db_identity  (uses DATABASE_URL exactly as the app would resolve it)."""
    from app.core.config import get_settings

    try:
        print("database identity OK:", assert_safe_test_database(get_settings().database_url))
        return 0
    except UnsafeTestDatabaseError as exc:
        print("ABORT:", exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
