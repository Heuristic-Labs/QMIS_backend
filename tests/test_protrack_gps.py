"""Authorized ProTrack GPS: mapping, role scope, vendor failures, Route 11."""

import os
import time
import uuid

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-phase0-local"
os.environ["ENVIRONMENT"] = "development"
os.environ["PROTRACK_ADMIN_ACCOUNT"] = ""
os.environ["PROTRACK_ADMIN_PASSWORD"] = ""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models import Student, User
from app.services import protrack as vendor

TM = ("transportmanager@qmis.edu", "transport123")
DRIVER = ("driver@qmis.edu", "driver123")
TEACHER = ("teacher@qmis.edu", "teacher123")
PARENT = ("parent@qmis.edu", "parent123")
STUDENT = ("student@qmis.edu", "student123")
ADMIN = ("admin@qmis.edu", "admin123")

MAPPED_IMEI = "355710090439063"
OTHER_IMEI = "355710090241659"
ROUTE11_IMEI = "355710090438966"


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _login(client, who):
    response = client.post("/api/v1/auth/login", json={"email": who[0], "password": who[1]})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _configure_vendor(monkeypatch, *, devices=None, tracks=None, list_error=None, track_error=None):
    settings.protrack_admin_account = "qmis-test"
    settings.protrack_admin_password = "not-a-real-secret"
    vendor.clear_runtime_caches()

    def _list(panel="admin"):
        if list_error:
            raise list_error
        return list(devices or [])

    def _track(imeis, panel="admin"):
        if track_error:
            raise track_error
        wanted = {str(item) for item in imeis}
        return [row for row in (tracks or []) if str(row.get("imei")) in wanted]

    monkeypatch.setattr(vendor, "list_devices", _list)
    monkeypatch.setattr(vendor, "track_imeis", _track)
    monkeypatch.setattr("app.services.protrack_access.vendor.list_devices", _list)
    monkeypatch.setattr("app.services.protrack_access.vendor.track_imeis", _track)


def _live_row(imei, *, age=10, speed=22, datastatus=2, lat=9.9312, lng=78.1461):
    return {
        "imei": imei,
        "latitude": lat,
        "longitude": lng,
        "speed": speed,
        "gpstime": int(time.time()) - age,
        "datastatus": datastatus,
    }


def _seed_fleet(client, *, route11=False):
    tm = _login(client, TM)
    vehicles = [
        {
            "id": "VEH-ROUTE1",
            "vehicleNumber": "TN58BB3769",
            "gpsImei": MAPPED_IMEI,
            "imei": MAPPED_IMEI,
            "driverName": "Seed Driver",
        },
        {
            "id": "VEH-ROUTE2",
            "vehicleNumber": "TN58BK3276",
            "gpsImei": OTHER_IMEI,
            "imei": OTHER_IMEI,
        },
    ]
    routes = [
        {
            "id": "RT-ROUTE1",
            "routeName": "Route 1",
            "vehicleId": "VEH-ROUTE1",
            "vehicleNumber": "TN58BB3769",
            "gpsImei": MAPPED_IMEI,
            "imei": MAPPED_IMEI,
            "startLocation": "Pickup",
            "endLocation": "Queen Mira International School",
        },
        {
            "id": "RT-ROUTE2",
            "routeName": "Route 2",
            "vehicleId": "VEH-ROUTE2",
            "vehicleNumber": "TN58BK3276",
            "gpsImei": OTHER_IMEI,
            "imei": OTHER_IMEI,
        },
    ]
    if route11:
        vehicles.append({
            "id": "VEH-ROUTE11",
            "vehicleNumber": "TN58BL4028",
            "gpsImei": ROUTE11_IMEI,
            "imei": ROUTE11_IMEI,
        })
        routes.append({
            "id": "RT-ROUTE11",
            "routeName": "Route 11",
            "vehicleId": "VEH-ROUTE11",
            "vehicleNumber": "TN58BL4028",
            "gpsImei": ROUTE11_IMEI,
            "imei": ROUTE11_IMEI,
        })
    assert client.put("/api/v1/ops/transport-vehicles", json=vehicles, headers=tm).status_code == 200
    assert client.put("/api/v1/ops/transport-routes", json=routes, headers=tm).status_code == 200
    return tm


def _ensure_student(*, admission, parent_email=None, student_email=None):
    db = SessionLocal()
    try:
        campus_id = db.query(User).filter(User.email == "admin@qmis.edu").one().campus_id
        parent = db.query(User).filter(User.email == parent_email).one() if parent_email else None
        student_user = db.query(User).filter(User.email == student_email).one() if student_email else None
        row = db.query(Student).filter(Student.admission_number == admission).one_or_none()
        if row is None:
            row = Student(
                id=uuid.uuid4(),
                campus_id=campus_id,
                admission_number=admission,
                full_name="GPS Child",
                class_name="Grade 6",
                parent_user_id=parent.id if parent else None,
                student_user_id=student_user.id if student_user else None,
            )
            db.add(row)
        else:
            row.parent_user_id = parent.id if parent else row.parent_user_id
            row.student_user_id = student_user.id if student_user else row.student_user_id
        db.commit()
        db.refresh(row)
        return str(row.id), row.admission_number
    finally:
        db.close()


def test_protrack_status_requires_auth(client):
    assert client.get("/api/v1/protrack/status").status_code == 401
    teacher = _login(client, TEACHER)
    assert client.get("/api/v1/protrack/status", headers=teacher).status_code == 403


def test_protrack_status_configured_flag(client, monkeypatch):
    _configure_vendor(monkeypatch, devices=[], tracks=[])
    admin = _login(client, ADMIN)
    body = client.get("/api/v1/protrack/status", headers=admin).json()
    assert body["configured"] is True
    parent = _login(client, PARENT)
    parent_body = client.get("/api/v1/protrack/status", headers=parent).json()
    assert "accounts" not in parent_body
    assert "uniqueOpenApiAccounts" not in parent_body


def test_device_discovery_is_fleet_only(client, monkeypatch):
    _configure_vendor(monkeypatch, devices=[{"imei": MAPPED_IMEI, "platenumber": "TN58BB3769"}], tracks=[])
    tm = _login(client, TM)
    response = client.get("/api/v1/protrack/devices", headers=tm)
    assert response.status_code == 200, response.text
    assert response.json()[0]["imei"] == MAPPED_IMEI
    parent = _login(client, PARENT)
    assert client.get("/api/v1/protrack/devices", headers=parent).status_code == 403
    driver = _login(client, DRIVER)
    assert client.get("/api/v1/protrack/devices", headers=driver).status_code == 403


def test_valid_vehicle_mapping_and_fleet_track(client, monkeypatch):
    _seed_fleet(client)
    _configure_vendor(
        monkeypatch,
        devices=[{"imei": MAPPED_IMEI}, {"imei": OTHER_IMEI}],
        tracks=[_live_row(MAPPED_IMEI), _live_row(OTHER_IMEI, speed=0)],
    )
    tm = _login(client, TM)
    fleet = client.get("/api/v1/protrack/fleet", headers=tm)
    assert fleet.status_code == 200, fleet.text
    rows = {row["vehicleId"]: row for row in fleet.json()["vehicles"]}
    assert rows["VEH-ROUTE1"]["mappingStatus"] == "mapped"
    assert rows["VEH-ROUTE1"]["latitude"] == 9.9312
    assert rows["VEH-ROUTE1"]["speed"] == 22
    assert rows["VEH-ROUTE1"]["etaAvailable"] is False
    vehicle = client.get("/api/v1/protrack/vehicles/VEH-ROUTE1", headers=tm)
    assert vehicle.status_code == 200, vehicle.text
    assert vehicle.json()["vehicle"]["imei"] == MAPPED_IMEI


def test_parent_and_student_track_only_assigned_bus(client, monkeypatch):
    tm = _seed_fleet(client)
    student_id, admission = _ensure_student(
        admission="ADM-GPS-1",
        parent_email="parent@qmis.edu",
        student_email="student@qmis.edu",
    )
    assigned = client.put(
        "/api/v1/ops/transport-student-assignments",
        json=[{
            "id": "TSA-GPS-1",
            "studentId": student_id,
            "admissionNumber": admission,
            "routeId": "RT-ROUTE1",
            "routeName": "Route 1",
            "vehicleId": "VEH-ROUTE1",
            "vehicleNumber": "TN58BB3769",
        }],
        headers=tm,
    )
    assert assigned.status_code == 200, assigned.text
    _configure_vendor(
        monkeypatch,
        devices=[{"imei": MAPPED_IMEI}, {"imei": OTHER_IMEI}],
        tracks=[_live_row(MAPPED_IMEI), _live_row(OTHER_IMEI, lat=9.90, lng=78.10)],
    )

    parent = _login(client, PARENT)
    mine = client.get(f"/api/v1/protrack/my-bus?studentId={student_id}", headers=parent)
    assert mine.status_code == 200, mine.text
    body = mine.json()
    assert body["assigned"] is True
    assert body["vehicle"]["vehicleNumber"] == "TN58BB3769"
    assert body["vehicle"]["latitude"] == 9.9312
    assert "imei" not in body["vehicle"]
    denied = client.get(f"/api/v1/protrack/track?imeis={OTHER_IMEI}", headers=parent)
    assert denied.status_code == 403
    transport = client.get("/api/v1/ops/my-transport", headers=parent)
    assert transport.status_code == 200, transport.text
    for collection in ("assignments", "routes", "vehicles", "activeDuties"):
        for row in transport.json().get(collection) or []:
            assert "imei" not in row
            assert "gpsImei" not in row

    student = _login(client, STUDENT)
    student_bus = client.get("/api/v1/protrack/my-bus", headers=student)
    assert student_bus.status_code == 200, student_bus.text
    assert student_bus.json()["vehicle"]["vehicleNumber"] == "TN58BB3769"
    assert client.get("/api/v1/protrack/fleet", headers=student).status_code == 403


def test_driver_tracks_only_assigned_vehicle(client, monkeypatch):
    tm = _seed_fleet(client)
    drivers = client.put(
        "/api/v1/ops/transport-drivers",
        json=[{
            "id": "TDR-GPS-1",
            "email": "driver@qmis.edu",
            "name": "Seed Driver",
            "vehicleNumber": "TN58BB3769",
            "routeAssigned": "Route 1",
        }],
        headers=tm,
    )
    assert drivers.status_code == 200, drivers.text
    _configure_vendor(
        monkeypatch,
        devices=[{"imei": MAPPED_IMEI}, {"imei": OTHER_IMEI}],
        tracks=[_live_row(MAPPED_IMEI), _live_row(OTHER_IMEI)],
    )
    driver = _login(client, DRIVER)
    mine = client.get("/api/v1/protrack/driver", headers=driver)
    assert mine.status_code == 200, mine.text
    assert mine.json()["vehicle"]["vehicleNumber"] == "TN58BB3769"
    assert "imei" not in mine.json()["vehicle"]
    other = client.get("/api/v1/protrack/vehicles/VEH-ROUTE2", headers=driver)
    assert other.status_code == 403
    assert client.get(f"/api/v1/protrack/track?imeis={OTHER_IMEI}", headers=driver).status_code == 403


def test_missing_allocation_and_offline_stale_invalid_timeout(client, monkeypatch):
    admin = _login(client, ADMIN)
    enquiry = client.post(
        "/api/v1/admissions/enquiries",
        json={
            "name": "No Bus Child",
            "mobile_number": "9000000099",
            "class_name": "Grade 6",
            "email": "parent.nobus@example.com",
            "source": "Walk-in",
        },
        headers=admin,
    )
    assert enquiry.status_code == 201, enquiry.text
    converted = client.post(f"/api/v1/admissions/enquiries/{enquiry.json()['id']}/convert", headers=admin)
    enrolled = client.post(
        f"/api/v1/admissions/{converted.json()['id']}/enroll",
        json={"parent_account_email": "parent.nobus@example.com", "parent_account_password": "Parent-Test-2026"},
        headers=admin,
    )
    assert enrolled.status_code == 200, enrolled.text
    login = client.post("/api/v1/auth/login", json={"email": "parent.nobus@example.com", "password": "Parent-Test-2026"})
    token = login.json()["access_token"]
    client.post(
        "/api/v1/auth/change-password",
        headers={"Authorization": f"Bearer {token}"},
        json={"current_password": "Parent-Test-2026", "new_password": "Parent-Test-2027"},
    )
    parent_none = _login(client, ("parent.nobus@example.com", "Parent-Test-2027"))
    missing = client.get("/api/v1/protrack/my-bus", headers=parent_none)
    assert missing.status_code == 200, missing.text
    assert missing.json()["state"] == "no_assignment"

    parent = _login(client, PARENT)

    tm = _seed_fleet(client)
    student_id, admission = _ensure_student(
        admission="ADM-GPS-2",
        parent_email="parent@qmis.edu",
        student_email="student@qmis.edu",
    )
    client.put(
        "/api/v1/ops/transport-student-assignments",
        json=[{
            "id": "TSA-GPS-2",
            "studentId": student_id,
            "admissionNumber": admission,
            "routeId": "RT-ROUTE1",
            "vehicleId": "VEH-ROUTE1",
            "vehicleNumber": "TN58BB3769",
        }],
        headers=tm,
    )

    _configure_vendor(
        monkeypatch,
        devices=[{"imei": MAPPED_IMEI}],
        tracks=[_live_row(MAPPED_IMEI, datastatus=4, speed=0)],
    )
    offline = client.get("/api/v1/protrack/my-bus", headers=parent).json()
    assert offline["state"] == "offline"

    _configure_vendor(
        monkeypatch,
        devices=[{"imei": MAPPED_IMEI}],
        tracks=[_live_row(MAPPED_IMEI, age=1200)],
    )
    stale = client.get("/api/v1/protrack/my-bus", headers=parent).json()
    assert stale["state"] == "stale"
    assert stale["vehicle"]["latitude"] == 9.9312

    _configure_vendor(
        monkeypatch,
        devices=[{"imei": MAPPED_IMEI}],
        tracks=[{"imei": MAPPED_IMEI, "latitude": "bad", "longitude": 78.1, "gpstime": int(time.time())}],
    )
    invalid = client.get("/api/v1/protrack/my-bus", headers=parent).json()
    assert invalid["state"] in {"vendor_unavailable", "no_position", "vendor_error"}

    timeout = HTTPException(status_code=502, detail={"code": "protrack_unreachable", "message": "timed out"})
    _configure_vendor(monkeypatch, devices=[{"imei": MAPPED_IMEI}], tracks=[], track_error=timeout)
    failed = client.get("/api/v1/protrack/my-bus", headers=parent).json()
    assert failed["state"] == "vendor_error"
    assert failed["vehicle"]["latitude"] is None


def test_route11_unavailable_is_not_replaced(client, monkeypatch):
    _seed_fleet(client, route11=True)
    _configure_vendor(
        monkeypatch,
        devices=[{"imei": MAPPED_IMEI}, {"imei": OTHER_IMEI}],
        tracks=[_live_row(MAPPED_IMEI), _live_row(OTHER_IMEI)],
    )
    tm = _login(client, TM)
    fleet = client.get("/api/v1/protrack/fleet", headers=tm).json()
    route11 = next(row for row in fleet["vehicles"] if row["vehicleId"] == "VEH-ROUTE11")
    assert route11["mappingStatus"] == "vendor_unavailable"
    assert route11["latitude"] is None
    assert route11["imei"] == ROUTE11_IMEI
    assert route11["vehicleNumber"] == "TN58BL4028"
    tracked = client.get("/api/v1/protrack/vehicles/VEH-ROUTE11", headers=tm).json()["vehicle"]
    assert tracked["state"] == "vendor_unavailable"
    assert tracked["latitude"] is None


def test_all_thirteen_client_vehicle_mappings_are_defined():
    from scripts.load_transport_gps_fleet import FLEET

    expected = {
        1: ("TN58BB3769", "355710090439063"),
        2: ("TN58BK3276", "355710090241659"),
        3: ("TN58BK3209", "355710090480810"),
        4: ("TN58BK4225", "355710090504106"),
        5: ("TN58BK4245", "355710090459319"),
        6: ("TN58AE4654", "355710090054235"),
        7: ("TN58AL8503", "355710090039731"),
        8: ("TN58AR4456", "355710090482493"),
        9: ("TN58AE4730", "355710090482956"),
        10: ("TN58AE4642", "355710090504122"),
        11: ("TN58BL4028", "355710090438966"),
        12: ("TN58AL8510", "355710090498671"),
        13: ("TN58AD3578", "355710090487369"),
    }
    assert FLEET == expected
    assert len({imei for _plate, imei in FLEET.values()}) == 13
