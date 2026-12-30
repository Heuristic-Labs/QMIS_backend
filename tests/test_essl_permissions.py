"""Least-privilege checks for the eSSL biometric API (synthetic demo roles only)."""

import io
import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-essl-permissions"
os.environ["RFID_IMPORT_ENABLED"] = "false"

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from auth_test_helpers import login_headers
from tests.conftest import reset_sqlite_memory_schema

READ_ENDPOINTS = ["/status", "/devices", "/mappings", "/mappings/report", "/mappings/unmapped", "/punches", "/day-status", "/mapping-candidates", "/directory"]


@pytest.fixture(scope="module")
def client():
    reset_sqlite_memory_schema()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _adms_stays_off(monkeypatch):
    monkeypatch.setattr(settings, "essl_adms_enabled", False)
    monkeypatch.setattr(settings, "rfid_import_enabled", False)


@pytest.mark.parametrize("who", [("teacher@qmis.edu", "teacher123"), ("gatekeeper@qmis.edu", "gatekeeper123"), ("driver@qmis.edu", "driver123")])
def test_non_hr_roles_cannot_read_biometric_configuration(client, who):
    headers = login_headers(client, *who)
    for path in READ_ENDPOINTS:
        assert client.get(f"/api/v1/essl{path}", headers=headers).status_code == 403, path


@pytest.mark.parametrize("who", [("teacher@qmis.edu", "teacher123"), ("gatekeeper@qmis.edu", "gatekeeper123"), ("coordinator@qmis.edu", "coord123")])
def test_non_hr_roles_cannot_change_mappings_or_import(client, who):
    headers = login_headers(client, *who)
    assert client.put("/api/v1/essl/mappings", headers=headers, json=[]).status_code == 403
    assert client.post("/api/v1/essl/mappings/pin", headers=headers, json={"deviceUserId": "1", "erpCode": "EMP-1"}).status_code == 403
    assert client.post("/api/v1/essl/mappings/reconcile", headers=headers).status_code == 403
    files = {"file": ("m.csv", io.BytesIO(b"pin,code\n1,EMP-1\n"), "text/csv")}
    assert client.post("/api/v1/essl/mappings/import-csv", headers=headers, files=files).status_code == 403
    files = {"file": ("p.csv", io.BytesIO(b"x\n"), "text/csv")}
    assert client.post("/api/v1/essl/import-csv", headers=headers, files=files).status_code == 403
    res = client.post("/api/v1/essl/ingest-attlog", headers=headers, json={"serial": "X", "attlog": "x"})
    assert res.status_code == 403


def test_hr_and_admin_keep_access(client):
    for who in (("admin@qmis.edu", "admin123"), ("hr@qmis.edu", "hr12345")):
        headers = login_headers(client, *who)
        for path in READ_ENDPOINTS:
            assert client.get(f"/api/v1/essl{path}", headers=headers).status_code == 200, (who[0], path)


def test_teacher_cannot_escalate_dashboard_audience(client):
    headers = login_headers(client, "teacher@qmis.edu", "teacher123")
    for asked in ("admin", "hr", "director", "anything"):
        res = client.get(f"/api/v1/essl/dashboard-summary?audience={asked}", headers=headers)
        assert res.status_code == 200
        data = res.json()
        assert data["audience"] == "teacher", asked
        assert "todayStaffPeople" not in data and "agents" not in data and "recentlyActiveAgents" not in data


def test_director_gets_director_view_but_not_admin_view(client):
    headers = login_headers(client, "director@qmis.edu", "director123")
    assert client.get("/api/v1/essl/dashboard-summary?audience=director", headers=headers).json()["audience"] == "director"
    assert client.get("/api/v1/essl/dashboard-summary?audience=admin", headers=headers).json()["audience"] == "teacher"


def test_admin_and_hr_get_requested_audience(client):
    admin = login_headers(client, "admin@qmis.edu", "admin123")
    assert client.get("/api/v1/essl/dashboard-summary?audience=admin", headers=admin).json()["audience"] == "admin"
    hr = login_headers(client, "hr@qmis.edu", "hr12345")
    assert client.get("/api/v1/essl/dashboard-summary?audience=hr", headers=hr).json()["audience"] == "hr"


def test_adms_remains_disabled_by_default():
    assert settings.essl_adms_enabled is False
