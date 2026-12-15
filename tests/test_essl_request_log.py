"""/iclock: unknown serials get 403 (never "OK"), and every device request is logged."""

import os
from datetime import timedelta

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-essl-reqlog"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models import EsslDeviceRequest, OpsRecord
from app.models.base import utcnow
from app.services import essl_adms as adms
from app.services import essl_request_log as reqlog
from tests.conftest import reset_sqlite_memory_schema

SN = "BJ2C225060891"
PANEL_SN = "AJP51817600"  # C3-200B access panel, always excluded


@pytest.fixture(scope="module")
def client():
    reset_sqlite_memory_schema()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _setup(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "essl_adms_enabled", True)
    monkeypatch.setattr(settings, "essl_allowed_serials", "")
    monkeypatch.setattr(settings, "essl_comm_key", "")
    monkeypatch.setattr(adms, "_mappings_path", lambda: tmp_path / "essl_user_mappings.json")
    with SessionLocal() as db:
        db.execute(delete(EsslDeviceRequest))
        db.commit()


def _logs():
    with SessionLocal() as db:
        return db.scalars(select(EsslDeviceRequest).order_by(EsslDeviceRequest.received_at)).all()


def _raw_pins_for(sn):
    with SessionLocal() as db:
        rows = db.scalars(select(OpsRecord).where(OpsRecord.collection == adms.RAW_COLLECTION)).all()
        return [r.body.get("deviceUserId") for r in rows if r.body.get("deviceSerial") == sn]


@pytest.mark.parametrize("sn", ["UNKNOWN999", PANEL_SN, ""])
def test_unknown_serial_handshake_is_403_and_logged(client, sn):
    res = client.get(f"/iclock/cdata?SN={sn}&options=all&pushver=2.4.1")
    assert res.status_code == 403
    assert "GET OPTION" not in res.text
    [row] = _logs()
    assert row.response_status == 403
    assert row.method == "GET" and row.path == "/iclock/cdata"
    assert row.device_sn == sn
    assert "rejected" in row.note


def test_unknown_serial_post_is_403_logged_and_not_stored(client):
    body = "777\t2026-12-14 08:00:00\t0\t1\t0\t0\n"
    res = client.post("/iclock/cdata?SN=TYPO225060891&table=ATTLOG&Stamp=9999", content=body)
    assert res.status_code == 403
    assert not res.text.startswith("OK")
    assert _raw_pins_for("TYPO225060891") == []
    [row] = _logs()
    assert row.response_status == 403
    assert row.body == body  # rejected attempts keep the body, so a typo'd serial is easy to spot
    assert "table=ATTLOG" in row.query_string
    assert "rejected" in row.note


def test_unknown_serial_operlog_is_also_rejected(client):
    res = client.post(f"/iclock/cdata?SN={PANEL_SN}&table=OPERLOG", content="OPLOG 1\n")
    assert res.status_code == 403


def test_known_serial_still_works_and_is_logged(client):
    opt = client.get(f"/iclock/cdata?SN={SN}&options=all")
    assert opt.status_code == 200
    assert "ATTLOGStamp=9999" in opt.text and "TimeZone=330" in opt.text

    body = "81\t2026-12-14 08:33:33\t0\t1\t0\t0\n"
    post = client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG&Stamp=9999", content=body)
    assert post.status_code == 200 and post.text == "OK: 1"
    assert client.get(f"/iclock/getrequest?SN={SN}").text == "OK"

    rows = _logs()
    assert [(r.method, r.path, r.response_status) for r in rows] == [
        ("GET", "/iclock/cdata", 200),
        ("POST", "/iclock/cdata", 200),
        ("GET", "/iclock/getrequest", 200),
    ]
    assert rows[1].body == body
    assert "stored=1" in rows[1].note
    assert "81" in _raw_pins_for(SN)


def test_comm_key_is_redacted_and_headers_not_stored(client):
    client.get(
        f"/iclock/cdata?SN={SN}&options=all&pushcommkey=SECRET123",
        headers={"X-API-Key": "should-not-be-logged"},
    )
    [row] = _logs()
    assert "SECRET123" not in row.query_string
    assert "pushcommkey=***" in row.query_string
    stored = " ".join(str(getattr(row, c.name)) for c in EsslDeviceRequest.__table__.columns)
    assert "should-not-be-logged" not in stored


def test_body_is_truncated_at_10kb(client):
    big = ("81\t2026-12-14 08:33:33\t0\t1\t0\t0\n" * 600).encode()
    assert len(big) > reqlog.MAX_BODY_BYTES
    client.post(f"/iclock/cdata?SN={SN}&table=ATTLOG", content=big)
    [row] = _logs()
    assert len(row.body.encode()) <= reqlog.MAX_BODY_BYTES
    assert row.body_bytes == len(big)


def test_old_rows_are_purged(client, monkeypatch):
    monkeypatch.setattr(settings, "essl_request_log_retention_days", 14)
    now = utcnow()
    with SessionLocal() as db:
        for age_days in (30, 15, 13, 0):
            db.add(
                EsslDeviceRequest(
                    received_at=now - timedelta(days=age_days),
                    method="GET", path="/iclock/getrequest", query_string="SN=" + SN,
                    device_sn=SN, body="", body_bytes=0, response_status=200, note=f"age {age_days}",
                )
            )
        db.commit()
        deleted = reqlog.purge_old_requests(db, now=now)
    assert deleted == 2
    assert sorted(r.note for r in _logs()) == ["age 0", "age 13"]


def test_purge_runs_on_its_own_while_logging(client, monkeypatch):
    with SessionLocal() as db:
        db.add(
            EsslDeviceRequest(
                received_at=utcnow() - timedelta(days=60), method="GET", path="/iclock/getrequest",
                query_string="", device_sn=SN, body="", body_bytes=0, response_status=200, note="stale",
            )
        )
        db.commit()
    monkeypatch.setattr(reqlog, "_last_purge_monotonic", None)  # due for an hourly purge
    client.get(f"/iclock/getrequest?SN={SN}")
    assert [r.note for r in _logs()] == ["poll"]
