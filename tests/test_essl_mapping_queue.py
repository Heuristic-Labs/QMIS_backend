"""HR/Admin mapping queue, punch listing, reconcile, and identity guards."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-essl-mapping-queue"
os.environ["ESSL_ADMS_ENABLED"] = "false"
os.environ["RFID_IMPORT_ENABLED"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models import HrEmployee, OpsRecord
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
def _settings(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "essl_adms_enabled", False)
    monkeypatch.setattr(settings, "rfid_import_enabled", False)
    monkeypatch.setattr(settings, "essl_agent_token", "t" * 40)
    monkeypatch.setattr(adms, "_mappings_path", lambda: tmp_path / "essl_user_mappings.json")


def _agent_headers():
    return {"X-ESSL-Agent-Token": "t" * 40}


def _ensure_employee(code: str, first: str, last: str) -> None:
    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        if db.scalar(select(HrEmployee).where(HrEmployee.employee_code == code)) is None:
            db.add(
                HrEmployee(
                    campus_id=campus_id,
                    employee_code=code,
                    first_name=first,
                    last_name=last,
                    email=f"{code.lower()}@qmis.edu",
                    status="Active",
                )
            )
            db.commit()


def test_seed_names_are_not_loaded(client):
    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    rows = client.get("/api/v1/essl/mappings", headers=headers).json()
    assert rows == []
    assert adms.SEED_MAPPINGS == ()


def test_unmapped_punch_stays_unresolved_without_seed_name(client):
    punch = {"serial": SN, "userId": "3", "logDate": "2026-12-20 08:10:00", "direction": "in"}
    res = client.post("/api/v1/essl/agent/punches", json={"agentId": "map-q", "punches": [punch]}, headers=_agent_headers())
    assert res.status_code == 200, res.text
    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    listed = client.get("/api/v1/essl/punches?q=3", headers=headers).json()
    row = next(item for item in listed["items"] if item["deviceUserId"] == "3")
    assert row["employeeName"] == "Unresolved"
    assert row["mappingStatus"] == "pending"
    assert row["deviceSerial"] == SN
    assert row["direction"] == "In"
    assert "Shalini" not in str(row)


def test_individual_pin_map_reconciles_historical_punches(client):
    _ensure_employee("EMP-MAP-080", "Shalini", "Nagendra")
    punches = [
        {"serial": SN, "userId": "80", "logDate": "2026-12-21 08:48:00", "direction": "in"},
        {"serial": SN, "userId": "80", "logDate": "2026-12-21 16:10:00", "direction": "out"},
        {"serial": SN, "userId": "81", "logDate": "2026-12-21 08:50:00", "direction": "in"},
    ]
    stored = client.post("/api/v1/essl/agent/punches", json={"agentId": "map-q", "punches": punches}, headers=_agent_headers())
    assert stored.status_code == 200, stored.text
    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    mapped = client.post(
        "/api/v1/essl/mappings/pin",
        headers=headers,
        json={"deviceUserId": "80", "erpCode": "EMP-MAP-080", "kind": "Staff"},
    )
    assert mapped.status_code == 200, mapped.text
    punches_page = client.get("/api/v1/essl/punches?q=80&mappingStatus=mapped", headers=headers).json()
    assert punches_page["total"] == 2
    assert all(item["erpCode"] == "EMP-MAP-080" for item in punches_page["items"])
    assert all(item["employeeName"] == "Shalini Nagendra" for item in punches_page["items"])

    pending = client.get("/api/v1/essl/mappings/unmapped?q=80", headers=headers).json()
    assert all(item["deviceUserId"] != "80" for item in pending["items"])
    still = client.get("/api/v1/essl/mappings/unmapped?q=81", headers=headers).json()
    assert any(item["deviceUserId"] == "81" for item in still["items"])
    assert still["pendingUniquePinCount"] >= 1
    assert still["pendingRawPunchCount"] >= still["pendingUniquePinCount"]

    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        raw = db.scalars(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-raw",
                OpsRecord.public_id == "RAW-BJ2C225060891-80-20261221084800",
            )
        ).first()
        day = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-attendance",
                OpsRecord.public_id == "BIO-EMP-MAP-080-2026-12-21",
            )
        )
        pending_day = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-attendance",
                OpsRecord.public_id == "BIO-DEV-80-2026-12-21",
            )
        )
    assert raw is not None
    assert raw.body["punchedAt"].startswith("2026-12-21 08:48")
    assert raw.body["deviceSerial"] == SN
    assert raw.body["mappingStatus"] == "mapped"
    assert day is not None
    assert day.body["employeeId"] == "EMP-MAP-080"
    assert pending_day is None


def test_verified_mapping_cannot_be_overwritten(client):
    _ensure_employee("EMP-MAP-080", "Shalini", "Nagendra")
    _ensure_employee("EMP-MAP-081", "G", "Vaiyapuri")
    headers = login_headers(client, "admin@qmis.edu", "admin123")
    first = client.post(
        "/api/v1/essl/mappings/pin",
        headers=headers,
        json={"deviceUserId": "80", "erpCode": "EMP-MAP-080", "kind": "Staff"},
    )
    assert first.status_code == 200, first.text
    conflict = client.post(
        "/api/v1/essl/mappings/pin",
        headers=headers,
        json={"deviceUserId": "80", "erpCode": "EMP-MAP-081", "kind": "Staff"},
    )
    assert conflict.status_code == 409
    listed = client.get("/api/v1/essl/mappings?q=80", headers=headers).json()
    rows = listed if isinstance(listed, list) else listed.get("items") or []
    match = next(item for item in rows if item["deviceUserId"] == "80")
    assert match["erpCode"] == "EMP-MAP-080"
    assert match["verificationStatus"] == "verified"
    assert match["erpName"] == "Shalini Nagendra"


def test_duplicate_erp_cannot_map_two_pins(client):
    _ensure_employee("EMP-MAP-080", "Shalini", "Nagendra")
    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    other = client.post(
        "/api/v1/essl/mappings/pin",
        headers=headers,
        json={"deviceUserId": "180", "erpCode": "EMP-MAP-080", "kind": "Staff"},
    )
    assert other.status_code == 409


def test_csv_import_keeps_existing_verified_mappings(client):
    _ensure_employee("EMP-MAP-082", "R", "Sivaranjani")
    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    csv_body = "deviceUserId,erpCode,name,kind\n82,EMP-MAP-082,R Sivaranjani,Staff\n"
    res = client.post(
        "/api/v1/essl/mappings/import-csv?validateErp=true",
        headers=headers,
        files={"file": ("mappings.csv", csv_body, "text/csv")},
    )
    assert res.status_code == 200, res.text
    listed = client.get("/api/v1/essl/mappings?page=1&pageSize=50", headers=headers).json()
    codes = {row["erpCode"] for row in listed["items"]}
    assert "EMP-MAP-080" in codes
    assert "EMP-MAP-082" in codes


def test_mapping_candidates_and_pagination(client):
    _ensure_employee("EMP-MAP-099", "Candidate", "Staff")
    headers = login_headers(client, "admin@qmis.edu", "admin123")
    staff = client.get("/api/v1/essl/mapping-candidates?kind=Staff&q=EMP-MAP-099", headers=headers).json()
    assert staff["total"] >= 1
    assert staff["items"][0]["erpCode"] == "EMP-MAP-099"
    punches = client.get("/api/v1/essl/punches?page=1&pageSize=1", headers=headers).json()
    assert punches["pageSize"] == 1
    assert "total" in punches
    mappings = client.get("/api/v1/essl/mappings?page=1&pageSize=1&status=verified", headers=headers).json()
    assert mappings["pageSize"] == 1
    assert mappings["total"] >= 1


def test_adms_stays_disabled():
    assert settings.essl_adms_enabled is False
    assert adms.adms_enabled() is False
