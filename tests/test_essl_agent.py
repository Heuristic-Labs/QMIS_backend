"""eTimeTrackLite sync agent: token-protected ingest endpoints + the on-site agent itself.

The agent runs against an SQLite stand-in for the eTimeTrackLite schema (DeviceLogs_<M>_<YYYY>,
Devices, Employees, Departments) and posts into the real FastAPI app via TestClient.
"""

import configparser
import importlib.util
import os
import sqlite3
from pathlib import Path

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-essl-agent"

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

TOKEN = "t" * 40
STAFF_SN = "BJ2C225060891"
GATE_SN = "BJ2C193960454"
UUC_SERIALS = (
    "UUC2244700037",
    "UUC2244200021",
    "UUC2244200005",
    "UUC2244200023",
    "UUC2244700050",
    "UUC2244700062",
)
AGENT_PATH = Path(__file__).resolve().parents[2] / "tools" / "essl-sync-agent" / "essl_sync_agent.py"


def _load_agent_module():
    spec = importlib.util.spec_from_file_location("essl_sync_agent", AGENT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


agent_mod = _load_agent_module()


@pytest.fixture(scope="module")
def client():
    reset_sqlite_memory_schema()
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def _settings(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "essl_agent_token", TOKEN)
    monkeypatch.setattr(settings, "essl_allowed_serials", "")
    monkeypatch.setattr(adms, "_mappings_path", lambda: tmp_path / "essl_user_mappings.json")


def _hdr(token=TOKEN):
    return {"X-ESSL-Agent-Token": token}


def _raw_rows():
    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        return [
            dict(r.body)
            for r in db.scalars(
                select(OpsRecord).where(OpsRecord.campus_id == campus_id, OpsRecord.collection == adms.RAW_COLLECTION)
            ).all()
        ]


# --- endpoint auth ---------------------------------------------------------


def test_agent_endpoints_disabled_without_server_token(client, monkeypatch):
    monkeypatch.setattr(settings, "essl_agent_token", "")
    res = client.post("/api/v1/essl/agent/heartbeat", json={}, headers=_hdr())
    assert res.status_code == 503


def test_agent_endpoints_reject_wrong_or_missing_token(client):
    assert client.post("/api/v1/essl/agent/heartbeat", json={}, headers=_hdr("wrong")).status_code == 401
    assert client.post("/api/v1/essl/agent/punches", json={"punches": []}).status_code == 401


def test_production_requires_long_agent_token():
    weak = settings.model_copy(update={"essl_agent_token": "short"})
    assert any("ESSL_AGENT_TOKEN" in p for p in weak.insecure_production_problems())


# --- ingest ----------------------------------------------------------------


def test_agent_punches_ingest_dedupe_and_reject(client):
    punches = [
        {"serial": STAFF_SN, "userId": "81", "logDate": "2026-12-14 08:33:33", "direction": "in"},
        {"serial": STAFF_SN, "userId": "81", "logDate": "2026-12-14 17:32:33", "direction": "out"},
        {"serial": "AJP51817600", "userId": "5", "logDate": "2026-12-14 09:00:00"},  # C3-200B panel
        {"serial": STAFF_SN, "userId": "", "logDate": "2026-12-14 09:00:00"},
        {"serial": STAFF_SN, "userId": "3", "logDate": "not-a-date"},
    ]
    res = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-test", "punches": punches}, headers=_hdr())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rawStored"] == 2
    assert body["rejected"] == 3
    reasons = sorted(i["reason"] for i in body["rejectedItems"])
    assert reasons == ["invalid_datetime", "missing_field", "serial_not_allowed"]

    again = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-test", "punches": punches[:2]}, headers=_hdr())
    assert again.json()["rawStored"] == 0
    assert again.json()["duplicates"] == 2

    rows = [r for r in _raw_rows() if r["deviceUserId"] == "81" and r["date"] == "2026-12-14"]
    assert len(rows) == 2
    assert {r["direction"] for r in rows} == {"In", "Out"}
    assert all(r["source"] == adms.AGENT_SOURCE for r in rows)


def test_approved_uuc_serials_are_allowed_and_unknown_stay_rejected(client):
    allowed = adms.allowed_serials()
    assert STAFF_SN in allowed
    assert GATE_SN in allowed
    for serial in UUC_SERIALS:
        assert serial in allowed
    assert "UUC9999999999" not in allowed
    assert "UNKNOWN999" not in allowed

    punches = [
        {"serial": serial, "userId": "9001", "logDate": f"2026-12-29 08:0{idx}:00", "direction": "in"}
        for idx, serial in enumerate(UUC_SERIALS)
    ]
    punches.append({"serial": "UUC9999999999", "userId": "9001", "logDate": "2026-12-29 08:10:00"})
    res = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-uuc", "punches": punches}, headers=_hdr())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["rawStored"] == 6
    assert body["rejected"] == 1
    assert body["rejectedItems"][0]["reason"] == "serial_not_allowed"
    assert body["rejectedItems"][0]["serial"] == "UUC9999999999"

    stored = {(row["deviceSerial"], row["deviceUserId"]) for row in _raw_rows() if row["date"] == "2026-12-29"}
    for serial in UUC_SERIALS:
        assert (serial, "9001") in stored
    assert ("UUC9999999999", "9001") not in stored

    admin = login_headers(client, "admin@qmis.edu", "admin123")
    listed = client.get("/api/v1/ops/biometric-attendance", headers=admin)
    assert listed.status_code == 200, listed.text
    day_rows = [row for row in listed.json() if row.get("deviceUserId") == "9001" and row.get("date") == "2026-12-29"]
    assert day_rows
    assert all(row.get("finalStatus") == "Pending mapping" for row in day_rows)
    assert all(row.get("mappingStatus") == "pending" for row in day_rows)
    assert all(not row.get("admissionNumber") and not row.get("employeeId") for row in day_rows)


def test_previously_rejected_uuc_punch_stores_on_retry(client, monkeypatch):
    serial = "UUC2244700037"
    punch = {"serial": serial, "userId": "9002", "logDate": "2026-12-29 09:15:00", "direction": "in"}
    known = adms.KNOWN_DEVICES
    monkeypatch.setattr(adms, "KNOWN_DEVICES", tuple(d for d in known if d["serial"] != serial))
    first = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-retry", "punches": [punch]}, headers=_hdr())
    assert first.status_code == 200, first.text
    assert first.json()["rawStored"] == 0
    assert first.json()["rejected"] == 1
    assert not any(row["deviceUserId"] == "9002" for row in _raw_rows())

    monkeypatch.setattr(adms, "KNOWN_DEVICES", known)
    retry = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-retry", "punches": [punch]}, headers=_hdr())
    assert retry.status_code == 200, retry.text
    assert retry.json()["rawStored"] == 1
    assert retry.json()["rejected"] == 0
    again = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-retry", "punches": [punch]}, headers=_hdr())
    assert again.json()["rawStored"] == 0
    assert again.json()["duplicates"] == 1


def test_agent_path_does_not_enable_direct_adms(client):
    assert settings.essl_adms_enabled is False
    assert adms.adms_enabled() is False
    disabled = client.post(
        f"/iclock/cdata?SN={STAFF_SN}&table=ATTLOG",
        content="81\t2026-12-29 10:00:00\t0\t1\t0\t0\t0\n",
    )
    assert disabled.status_code == 200
    assert "OK" in disabled.text


def test_batch_limit(client):
    punches = [{"serial": STAFF_SN, "userId": "1", "logDate": "2026-12-14 08:00:00"}] * (adms.AGENT_MAX_BATCH + 1)
    res = client.post("/api/v1/essl/agent/punches", json={"punches": punches}, headers=_hdr())
    assert res.status_code == 413


def test_status_reports_agent_and_real_punches(client):
    admin = login_headers(client, "admin@qmis.edu", "admin123")
    status = client.get("/api/v1/essl/status", headers=admin).json()
    assert status["agentEnabled"] is True
    assert status["realDevicePunchConfirmed"] is True
    agent = next(a for a in status["agents"] if a["agentId"] == "ettl-test")
    assert agent["totals"]["rawStored"] >= 2
    assert agent["latestPunchAt"].startswith("2026-12-14 17:32")


# --- the on-site agent against a fake eTimeTrackLite database ---------------


def _fake_ettl(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE Devices (DeviceId INTEGER, DeviceFName TEXT, SerialNumber TEXT);
        INSERT INTO Devices VALUES (1, 'Staff', 'BJ2C225060891'), (2, 'GATE1', 'BJ2C193960454'), (3, 'Orphan', NULL);
        CREATE TABLE DeviceLogs_11_2026 (DeviceLogId INTEGER PRIMARY KEY, UserId TEXT, LogDate TEXT, DeviceId INTEGER, Direction TEXT);
        CREATE TABLE DeviceLogs_12_2026 (DeviceLogId INTEGER PRIMARY KEY, UserId TEXT, LogDate TEXT, DeviceId INTEGER, Direction TEXT);
        CREATE TABLE DeviceLogs_1_2025 (DeviceLogId INTEGER PRIMARY KEY, UserId TEXT, LogDate TEXT, DeviceId INTEGER, Direction TEXT);
        INSERT INTO DeviceLogs_11_2026 VALUES (1, '3', '2026-11-28 08:39:46', 1, 'in');
        INSERT INTO DeviceLogs_12_2026 VALUES
          (1, '3',  '2026-12-01 08:39:46', 1, 'in'),
          (2, '3',  '2026-12-01 18:36:04', 1, 'out'),
          (3, '80', '2026-12-01 08:55:22', 1, 'in'),
          (4, '501','2026-12-01 07:58:10', 2, 'in'),
          (5, '502','2026-12-01 08:01:00', 3, 'in');
        INSERT INTO DeviceLogs_1_2025 VALUES (1, '3', '2025-01-02 08:00:00', 1, 'in');
        CREATE TABLE Departments (DepartmentId INTEGER, DepartmentFName TEXT);
        INSERT INTO Departments VALUES (1, 'Admin'), (2, '8-B');
        CREATE TABLE Employees (EmployeeId INTEGER, EmployeeCode TEXT, EmployeeName TEXT, DepartmentId INTEGER, Designation TEXT);
        INSERT INTO Employees VALUES (1, '3', 'Shalini Muruga Pandian', 1, 'AVP'), (2, '501', 'Student One', 2, NULL), (3, '', 'Blank', 1, NULL);
        """
    )
    conn.commit()
    return conn


def _agent_config(tmp_path, start_date="2026-12-01"):
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_dict(
        {
            "erp": {"agent_id": "ettl-fake"},
            "sync": {"start_date": start_date, "batch_size": "2", "rescan_ids": "1", "log_file": ""},
        }
    )
    return agent_mod.Config(parser, str(tmp_path / "config.ini"))


def _post_via(client):
    def post(path, payload):
        res = client.post("/api/v1" + path, json=payload, headers=_hdr())
        if res.status_code != 200:
            raise agent_mod.ErpError("HTTP %s: %s" % (res.status_code, res.text))
        return res.json()

    return post


def test_agent_sync_end_to_end(client, tmp_path):
    cfg = _agent_config(tmp_path)
    db = agent_mod.EttlDatabase(_fake_ettl(":memory:"), cfg, dialect="sqlite")
    state_path = str(tmp_path / "state.json")

    assert db.log_tables(agent_mod.date(2026, 12, 1)) == ["DeviceLogs_12_2026"]

    agent = agent_mod.SyncAgent(cfg, db, _post_via(client), state_path)
    first = agent.run_once()
    assert first["read"] == 5
    assert first["sent"] == 4  # DeviceId 3 has no serial
    assert first["skippedNoSerial"] == 1
    assert first["rawStored"] == 4
    assert agent_mod.load_state(state_path)["watermarks"] == {"DeviceLogs_12_2026": 5}

    # New punch arrives; second pass re-reads 1 id below the watermark (duplicate) + the new one.
    db.conn.execute("INSERT INTO DeviceLogs_12_2026 VALUES (6, '80', '2026-12-01 20:15:10', 1, 'out')")
    second = agent_mod.SyncAgent(cfg, db, _post_via(client), state_path).run_once()
    assert second["rawStored"] == 1
    assert agent_mod.load_state(state_path)["watermarks"] == {"DeviceLogs_12_2026": 6}

    pins = {(r["deviceSerial"], r["deviceUserId"], r["punchedAt"][:16]) for r in _raw_rows()}
    assert (GATE_SN, "501", "2026-12-01 07:58") in pins
    assert (STAFF_SN, "80", "2026-12-01 20:15") in pins
    assert not any(p[1] == "502" for p in pins)


def test_agent_does_not_advance_watermark_when_erp_fails(tmp_path):
    cfg = _agent_config(tmp_path)
    db = agent_mod.EttlDatabase(_fake_ettl(":memory:"), cfg, dialect="sqlite")
    state_path = str(tmp_path / "state.json")

    def down(path, payload):
        raise agent_mod.ErpError("ERP unreachable")

    with pytest.raises(agent_mod.ErpError):
        agent_mod.SyncAgent(cfg, db, down, state_path).run_once()
    assert "watermarks" not in agent_mod.load_state(state_path)


def test_agent_dry_run_sends_nothing(tmp_path, capsys):
    cfg = _agent_config(tmp_path)
    db = agent_mod.EttlDatabase(_fake_ettl(":memory:"), cfg, dialect="sqlite")
    summary = agent_mod.SyncAgent(cfg, db, None, str(tmp_path / "state.json")).run_once(dry_run=True)
    assert summary["read"] == 5 and summary["sent"] == 0
    assert '"userId": "501"' in capsys.readouterr().out
    assert not (tmp_path / "state.json").exists()


def test_agent_refuses_non_select(tmp_path):
    cfg = _agent_config(tmp_path)
    db = agent_mod.EttlDatabase(_fake_ettl(":memory:"), cfg, dialect="sqlite")
    with pytest.raises(RuntimeError):
        db._rows("DELETE FROM Devices")


def test_empty_agent_direction_is_not_stored_as_out(client):
    punch = {"serial": STAFF_SN, "userId": "701", "logDate": "2026-12-30 08:11:00", "direction": ""}
    res = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-test", "punches": [punch]}, headers=_hdr())
    assert res.status_code == 200, res.text
    assert res.json()["rawStored"] == 1
    rows = [r for r in _raw_rows() if r["deviceUserId"] == "701"]
    assert len(rows) == 1
    assert rows[0]["direction"] == ""
    assert rows[0]["punchedAt"].startswith("2026-12-30 08:11")
    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    listed = client.get("/api/v1/essl/punches?q=701", headers=headers).json()
    assert listed["items"][0]["direction"] == ""


def test_unknown_direction_single_and_later_punches_keep_history(client):
    punches = [
        {"serial": STAFF_SN, "userId": "702", "logDate": "2026-12-30 08:05:00"},
        {"serial": STAFF_SN, "userId": "702", "logDate": "2026-12-30 08:05:00"},
        {"serial": STAFF_SN, "userId": "702", "logDate": "2026-12-30 16:40:00"},
        {"serial": STAFF_SN, "userId": "703", "logDate": "2026-12-30 08:20:00"},
    ]
    first = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-test", "punches": punches}, headers=_hdr())
    assert first.status_code == 200, first.text
    assert first.json()["rawStored"] == 3
    assert first.json()["duplicates"] == 1
    again = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-test", "punches": punches[:3]}, headers=_hdr())
    assert again.json()["rawStored"] == 0
    assert again.json()["duplicates"] == 3

    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    days = client.get("/api/v1/essl/day-status?date=2026-12-30&q=702", headers=headers).json()
    row = next(item for item in days["items"] if item["deviceUserId"] == "702")
    assert row["punchCount"] == 2
    assert row["firstPunchAt"].startswith("2026-12-30 08:05")
    assert row["lastPunchAt"].startswith("2026-12-30 16:40")
    assert [p["direction"] for p in row["punches"]] == ["", ""]
    assert row["biometricStatus"] == "Present"

    single = client.get("/api/v1/essl/day-status?date=2026-12-30&q=703", headers=headers).json()
    one = next(item for item in single["items"] if item["deviceUserId"] == "703")
    assert one["punchCount"] == 1
    assert one["firstPunchAt"] == one["lastPunchAt"]
    assert one["biometricStatus"] == "Half Day"
    assert one["mappingStatus"] == "pending"


def test_historical_false_out_is_shown_as_unknown_without_rewriting_raw(client):
    punch = {"serial": STAFF_SN, "userId": "704", "logDate": "2026-12-29 09:01:02", "direction": ""}
    stored = client.post("/api/v1/essl/agent/punches", json={"agentId": "ettl-test", "punches": [punch]}, headers=_hdr())
    assert stored.status_code == 200, stored.text
    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        rec = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == adms.RAW_COLLECTION,
                OpsRecord.public_id == f"RAW-{STAFF_SN}-704-20261229090102",
            )
        )
        body = dict(rec.body)
        body["direction"] = "Out"
        body["statusCode"] = "1"
        rec.body = body
        db.commit()
        punched_at = body["punchedAt"]
        raw_line = body["rawLine"]

    headers = login_headers(client, "hr@qmis.edu", "hr12345")
    listed = client.get("/api/v1/essl/punches?q=704", headers=headers).json()
    assert listed["items"][0]["direction"] == ""
    days = client.get("/api/v1/essl/day-status?q=704", headers=headers).json()
    assert days["items"][0]["punches"][0]["direction"] == ""

    with SessionLocal() as db:
        campus_id = adms.resolve_campus_id(db)
        rec = db.scalar(
            select(OpsRecord).where(
                OpsRecord.campus_id == campus_id,
                OpsRecord.collection == adms.RAW_COLLECTION,
                OpsRecord.public_id == f"RAW-{STAFF_SN}-704-20261229090102",
            )
        )
        assert rec.body["direction"] == "Out"
        assert rec.body["punchedAt"] == punched_at
        assert rec.body["rawLine"] == raw_line


def test_agent_push_users_and_directory(client, tmp_path):
    cfg = _agent_config(tmp_path)
    db = agent_mod.EttlDatabase(_fake_ettl(":memory:"), cfg, dialect="sqlite")
    result = agent_mod.SyncAgent(cfg, db, _post_via(client), str(tmp_path / "state.json")).push_users()
    assert result == {"saved": 2}

    admin = login_headers(client, "admin@qmis.edu", "admin123")
    directory = client.get("/api/v1/essl/directory", headers=admin).json()
    by_id = {u["deviceUserId"]: u for u in directory["users"]}
    assert by_id["3"]["department"] == "Admin"
    assert by_id["501"]["department"] == "8-B"
