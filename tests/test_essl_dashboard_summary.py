"""Biometric dashboard summary + mapping CSV import (synthetic only)."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-essl-dashboard"
os.environ["ESSL_ADMS_ENABLED"] = "true"
os.environ["RFID_IMPORT_ENABLED"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models import OpsRecord
from app.services import essl_adms as adms
from auth_test_helpers import login_headers
from tests.conftest import reset_sqlite_memory_schema

SN = "BJ2C225060891"


@pytest.fixture(scope="module")
def client():
    reset_sqlite_memory_schema()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _enable_adms(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "essl_adms_enabled", True)
    monkeypatch.setattr(settings, "rfid_import_enabled", False)
    monkeypatch.setattr(adms, "_mappings_path", lambda: tmp_path / "essl_user_mappings.json")


def test_dashboard_summary_empty_state(client):
    headers = login_headers(client, "admin@qmis.edu", "admin123")
    res = client.get("/api/v1/essl/dashboard-summary?audience=admin", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["audience"] == "admin"
    assert body["todayRawPunches"] == 0
    assert body["todayUniquePeople"] == 0
    assert body["liveDeviceConnectivity"] in {"pending", "stored_only", "agent_historical", "agent_recent"}
    assert "Historical punches do not prove" in body["disclaimer"]
    # Production default remains off outside this test monkeypatch — flag reflects current settings.
    assert "admsEnabled" in body


def test_dashboard_summary_counts_unique_people_not_raw_events(client, monkeypatch):
    monkeypatch.setattr(adms, "_campus_today_iso", lambda: "2024-07-01")
    headers = login_headers(client, "admin@qmis.edu", "admin123")
    body = (
        "3\t2024-07-01 08:39:46\t0\t1\t0\t0\t0\n"
        "3\t2024-07-01 18:36:04\t1\t1\t0\t0\t0\n"
    )
    post = client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG&Stamp=1", content=body)
    assert post.status_code == 200
    assert post.text.strip() == "OK: 2"

    res = client.get("/api/v1/essl/dashboard-summary?audience=hr", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["audience"] == "hr"
    assert data["todayRawPunches"] == 2
    assert data["todayUniquePeople"] == 1
    assert data["focus"]["staffPeopleToday"] >= 0
    # Historical stored punches alone must not report agent_recent without heartbeat.
    assert data["liveDeviceConnectivity"] != "agent_recent"


def test_teacher_audience_withholds_school_wide_device_health(client):
    headers = login_headers(client, "admin@qmis.edu", "admin123")
    res = client.get("/api/v1/essl/dashboard-summary?audience=teacher", headers=headers)
    assert res.status_code == 200
    data = res.json()
    assert data["audience"] == "teacher"
    assert "recentlyActiveAgents" not in data
    assert "todayStaffPeople" not in data
    assert "todayStudentPeople" in data


def test_duplicate_punch_does_not_inflate_raw_count_twice(client, monkeypatch):
    monkeypatch.setattr(adms, "_campus_today_iso", lambda: "2024-07-02")
    line = "79\t2024-07-02 09:00:00\t0\t1\t0\t0\t0\n"
    first = client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG&Stamp=2", content=line)
    second = client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG&Stamp=3", content=line)
    assert first.text.strip() == "OK: 1"
    assert second.text.strip() == "OK: 1"  # device ACK includes duplicate attempts
    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        raw = db.scalars(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-raw",
            )
        ).all()
    today_raw = [r for r in raw if str((r.body or {}).get("date") or "") == "2024-07-02"]
    assert len(today_raw) == 1


def test_mapping_csv_import_validates_and_rejects_duplicates(client, tmp_path, monkeypatch):
    monkeypatch.setattr(adms, "_mappings_path", lambda: tmp_path / "map.csv.json")
    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    csv_body = (
        "deviceUserId,erpCode,name,kind\n"
        "9001,EMP-MISSING,Ghost Staff,Staff\n"
        "9001,EMP-OTHER,Conflict,Staff\n"
    )
    files = {"file": ("mappings.csv", csv_body, "text/csv")}
    res = client.post(
        "/api/v1/essl/mappings/import-csv?validateErp=true",
        headers=headers,
        files=files,
    )
    assert res.status_code == 200
    data = res.json()
    assert data["saved"] == 0
    assert data["importedRows"] == 2
    assert any(row.get("reason") for row in data.get("rejected") or [])


def test_mapping_csv_import_without_erp_validation(client, tmp_path, monkeypatch):
    monkeypatch.setattr(adms, "_mappings_path", lambda: tmp_path / "map2.csv.json")
    headers = login_headers(client, "admin@qmis.edu", "admin123")
    csv_body = "pin,erpCode,name,kind\n9100,EMP-PILOT-1,Pilot One,Staff\n"
    files = {"file": ("mappings.csv", csv_body, "text/csv")}
    res = client.post(
        "/api/v1/essl/mappings/import-csv?validateErp=false",
        headers=headers,
        files=files,
    )
    assert res.status_code == 200
    data = res.json()
    assert data["saved"] == 1
    assert data["mappings"][0]["deviceUserId"] == "9100"


def test_dashboard_summary_requires_auth(client):
    res = client.get("/api/v1/essl/dashboard-summary")
    assert res.status_code in {401, 403}
