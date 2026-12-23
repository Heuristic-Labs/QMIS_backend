"""Multi-account ProTrack authentication, token cache, and duplicate IMEI handling."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-phase0-local"
os.environ["ENVIRONMENT"] = "development"
os.environ["PROTRACK_ADMIN_ACCOUNT"] = ""
os.environ["PROTRACK_ADMIN_PASSWORD"] = ""

from app.core.config import settings
from app.services import protrack as vendor


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.content = b"{}"
        self.text = str(payload)

    def json(self):
        return self._payload


def _configure_three_accounts():
    settings.protrack_admin_account = "QMISAPI"
    settings.protrack_admin_password = "admin-secret"
    settings.protrack_parent_account = "RAMCOAPI"
    settings.protrack_parent_password = "parent-secret"
    settings.protrack_secondary_account = "NMINFOTECHAPI"
    settings.protrack_secondary_password = "secondary-secret"
    vendor.clear_runtime_caches()


def test_three_accounts_authenticate_independently(monkeypatch):
    _configure_three_accounts()
    calls = []

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            calls.append((url, dict(params or {})))
            if url.endswith("/api/authorization"):
                account = params["account"]
                return _FakeResponse({"code": 0, "record": {"access_token": f"token-{account}", "expires_in": 7200}})
            raise AssertionError(url)

    monkeypatch.setattr(vendor.httpx, "Client", FakeClient)
    tokens = {
        account: vendor._authorize_account(account, password)
        for _label, account, password in vendor._configured_accounts()
    }
    assert tokens == {
        "QMISAPI": "token-QMISAPI",
        "RAMCOAPI": "token-RAMCOAPI",
        "NMINFOTECHAPI": "token-NMINFOTECHAPI",
    }
    vendor._authorize_account("QMISAPI", "admin-secret")
    vendor._authorize_account("RAMCOAPI", "parent-secret")
    auth_accounts = [params["account"] for url, params in calls if url.endswith("/api/authorization")]
    assert auth_accounts == ["QMISAPI", "RAMCOAPI", "NMINFOTECHAPI"]


def test_token_cache_is_keyed_by_account(monkeypatch):
    _configure_three_accounts()
    issued = {"QMISAPI": 0, "RAMCOAPI": 0}

    class FakeClient:
        def __init__(self, timeout=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, params=None):
            account = params["account"]
            issued[account] = issued.get(account, 0) + 1
            return _FakeResponse({"code": 0, "record": {"access_token": f"{account}-{issued[account]}", "expires_in": 7200}})

    monkeypatch.setattr(vendor.httpx, "Client", FakeClient)
    first_admin = vendor._authorize_account("QMISAPI", "admin-secret")
    first_parent = vendor._authorize_account("RAMCOAPI", "parent-secret")
    assert vendor._authorize_account("QMISAPI", "admin-secret") == first_admin
    assert vendor._authorize_account("RAMCOAPI", "parent-secret") == first_parent
    assert issued["QMISAPI"] == 1
    assert issued["RAMCOAPI"] == 1


def test_duplicate_imei_keeps_first_account_and_records_both(monkeypatch):
    _configure_three_accounts()
    shared = "355710090439063"

    def fake_list(account, password):
        if account == "QMISAPI":
            rows = [{"imei": shared, "devicename": "Route No.1_TN58BB3769"}]
        elif account == "NMINFOTECHAPI":
            rows = [{"imei": shared, "devicename": "Route No.1_TN58BB3769"}]
        else:
            rows = [{"imei": "999999999999999", "devicename": "other"}]
        for row in rows:
            vendor._remember_imei_account(row["imei"], account)
        return rows

    monkeypatch.setattr(vendor, "_list_devices_account", fake_list)
    rows = vendor.list_devices("admin")
    imeis = [row["imei"] for row in rows]
    assert imeis.count(shared) == 1
    assert vendor._imei_owners[shared] == "qmisapi"
    assert vendor.imei_vendor_accounts(shared) == ["qmisapi", "nminfotechapi"]
    assert vendor.duplicate_imeis()[shared] == ["qmisapi", "nminfotechapi"]
    discovery = {row["account"]: row for row in vendor.account_discovery()}
    assert discovery["QMISAPI"]["ok"] is True
    assert discovery["RAMCOAPI"]["deviceCount"] == 1
    assert discovery["NMINFOTECHAPI"]["deviceCount"] == 1


def test_account_error_does_not_block_other_accounts(monkeypatch):
    _configure_three_accounts()
    from fastapi import HTTPException

    def fake_list(account, password):
        if account == "RAMCOAPI":
            raise HTTPException(status_code=502, detail={"code": "protrack_auth_failed", "message": "login failed"})
        rows = [{"imei": "355710090241659"}]
        vendor._remember_imei_account(rows[0]["imei"], account)
        return rows

    monkeypatch.setattr(vendor, "_list_devices_account", fake_list)
    rows = vendor.list_devices("admin")
    assert rows[0]["imei"] == "355710090241659"
    discovery = {row["account"]: row for row in vendor.account_discovery()}
    assert discovery["RAMCOAPI"]["ok"] is False
    assert discovery["QMISAPI"]["ok"] is True
