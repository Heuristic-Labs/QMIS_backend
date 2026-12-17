"""The test-database identity guard must refuse every protected target and accept disposable ones."""

import pytest

from app.core.db_identity import UnsafeTestDatabaseError, assert_safe_test_database

PG = "postgresql+psycopg://u:p%40ss@{host}:{port}/{db}"


@pytest.mark.parametrize(
    "url",
    [
        PG.format(host="localhost", port=5432, db="qmis_erp_staging"),
        PG.format(host="localhost", port=5432, db="qmis_erp_production_candidate"),
        PG.format(host="localhost", port=5432, db="qmis_erp"),
        PG.format(host="qmis-erp-db.abc.ap-south-1.rds.amazonaws.com", port=5432, db="qmis_erp_clone"),
        PG.format(host="localhost", port=15432, db="qmis_erp_clone"),
        PG.format(host="localhost", port=5432, db="some_unknown_db"),
        PG.format(host="localhost", port=5432, db="postgres"),
    ],
)
def test_protected_targets_are_refused(url):
    with pytest.raises(UnsafeTestDatabaseError):
        assert_safe_test_database(url)


@pytest.mark.parametrize(
    "url",
    [
        "sqlite+pysqlite:///:memory:",
        "sqlite:///qmis_erp_e2e.db",
        PG.format(host="localhost", port=5432, db="qmis_erp_e2e_clone_20261217"),
        PG.format(host="127.0.0.1", port=5432, db="qmis_erp_test_unit"),
    ],
)
def test_disposable_targets_are_accepted(url):
    assert_safe_test_database(url)


def test_error_message_never_contains_password():
    with pytest.raises(UnsafeTestDatabaseError) as err:
        assert_safe_test_database(PG.format(host="localhost", port=5432, db="qmis_erp_staging"))
    assert "p%40ss" not in str(err.value) and "p@ss" not in str(err.value)
