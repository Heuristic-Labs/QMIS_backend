"""Live eSSL ADMS (iClock) ingest + day rollup into biometric-attendance."""

import os
from datetime import date

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-essl-adms"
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
    # Keep tests off the developer's real uploads/essl_user_mappings.json
    monkeypatch.setattr(adms, "_mappings_path", lambda: tmp_path / "essl_user_mappings.json")


def test_parse_attlog_line():
    row = adms.parse_attlog_line("3\t2024-07-01 08:39:46\t0\t1\t0\t0\t0")
    assert row["deviceUserId"] == "3"
    assert row["clock"] == "08:39"
    assert row["direction"] == "In"
    assert row["date"] == "2024-07-01"


def test_parse_attlog_empty_direction_is_not_out():
    row = adms.parse_attlog_line("3\t2024-07-01 08:39:46\t\t1\t0\t0")
    assert row["statusCode"] == ""
    assert row["direction"] == ""
    assert row["verifyType"] == "1"


def test_iclock_options_and_attlog_ingest(client):
    opt = client.get(f"/iclock/cdata?SN={SN}&options=all")
    assert opt.status_code == 200
    assert f"GET OPTION FROM: {SN}" in opt.text
    assert "Realtime=1" in opt.text

    body = (
        "3\t2024-07-01 08:39:46\t0\t1\t0\t0\t0\n"
        "3\t2024-07-01 18:36:04\t1\t1\t0\t0\t0\n"
    )
    post = client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG&Stamp=9999", content=body)
    assert post.status_code == 200
    assert post.text.strip() == "OK: 2"

    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        raw = db.scalars(
            select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == "biometric-raw")
        ).all()
        days = db.scalars(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id, OpsRecord.collection == "biometric-attendance"
            )
        ).all()
    assert len(raw) == 2
    day = next(r for r in days if r.public_id.startswith("BIO-DEV-3-"))
    assert day.body["morningCheckIn"] == "08:39"
    assert day.body["afternoonCheckOut"] == "18:36"
    assert day.body["person"] == "Device user 3"
    assert day.body["mapped"] is False


def test_unknown_serial_is_rejected(client, monkeypatch):
    # 403, not "OK: 0": an OK makes the device discard punches it believes were delivered.
    monkeypatch.setattr(settings, "essl_adms_enabled", True)
    resp = client.post(
        "/iclock/cdata?SN=UNKNOWN999&table=ATTLOG",
        content="1\t2024-07-01 09:00:00\t0\t1\t0\t0\t0\n",
    )
    assert resp.status_code == 403
    assert not resp.text.startswith("OK")


def test_mapping_erp_code_changes_day_id(client):
    admin = login_headers(client, "admin@qmis.edu", "admin123")
    from app.models import HrEmployee

    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        if db.scalar(select(HrEmployee).where(HrEmployee.employee_code == "EMP-SHA-001")) is None:
            db.add(
                HrEmployee(
                    campus_id=campus_id,
                    employee_code="EMP-SHA-001",
                    first_name="Shalini",
                    last_name="Muruga",
                    email="shalini.essl.test@qmis.edu",
                    status="Active",
                )
            )
            db.commit()

    put = client.put(
        "/api/v1/essl/mappings",
        headers=admin,
        json=[{"deviceUserId": "3", "name": "Shalini Muruga Pandian", "kind": "Staff", "erpCode": "EMP-SHA-001"}],
    )
    assert put.status_code == 200, put.text
    assert put.json()["saved"] == 1

    body = "3\t2024-07-02 08:10:00\t0\t1\t0\t0\t0\n"
    assert client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=body).text.strip() == "OK: 1"

    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        row = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-attendance",
                OpsRecord.public_id == "BIO-EMP-SHA-001-2024-07-02",
            )
        )
        raw = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-raw",
                OpsRecord.public_id == "RAW-BJ2C225060891-3-20240702081000",
            )
        )
    assert row is not None
    assert row.body["employeeId"] == "EMP-SHA-001"
    assert row.body["morningCheckIn"] == "08:10"
    assert row.body["finalized"] is False
    assert raw is not None
    assert raw.body["mappingStatus"] == "mapped"
    assert raw.body.get("ingestedAt")


def test_duplicate_raw_punch_is_skipped(client):
    body = "999999\t2026-12-09 08:33:33\t0\t1\t0\t0\n"
    first = client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG&Stamp=1", content=body)
    second = client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG&Stamp=1", content=body)
    assert first.text.strip() == "OK: 1"
    assert second.text.strip() == "OK: 1"  # device ack
    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        raw = db.scalars(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-raw",
                OpsRecord.public_id == "RAW-BJ2C225060891-999999-20261209083333",
            )
        ).all()
        day = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == "biometric-attendance",
                OpsRecord.public_id == "BIO-DEV-999999-2026-12-09",
            )
        )
    assert len(raw) == 1
    assert day is not None
    assert day.body["mappingStatus"] == "pending"
    assert day.body["finalStatus"] == "Pending mapping"
    assert day.body["finalized"] is False


def test_getrequest_and_pushver(client):
    assert client.get(f"/iclock/getrequest?SN={SN}").text.strip() == "OK"
    opt = client.get(f"/iclock/cdata?SN={SN}&options=all&pushver=2.4.1")
    assert opt.status_code == 200
    assert "GET OPTION FROM:" in opt.text


def test_csv_import_option_a(client):
    admin = login_headers(client, "admin@qmis.edu", "admin123")
    csv_text = (
        "User ID,Name,Date and time,In or Out,Device serial number\n"
        "80,Vaiyapuri Gurusamy,2024-07-01 08:55:22,In,BJ2C225060891\n"
        "80,Vaiyapuri Gurusamy,2024-07-01 20:15:10,Out,BJ2C225060891\n"
    )
    resp = client.post(
        "/api/v1/essl/import-csv",
        headers=admin,
        files={"file": ("punches.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["accepted"] == 2
    assert data["daysUpdated"] >= 1


def test_status_endpoint(client):
    admin = login_headers(client, "admin@qmis.edu", "admin123")
    data = client.get("/api/v1/essl/status", headers=admin).json()
    assert data["enabled"] is True
    assert SN in data["allowedSerials"]
    assert data["pilotSerial"] == SN
