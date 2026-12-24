"""Focused checks for Director Home Fun, transport expenses, canteen collections, Home Fun visibility."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-phase0-local"
os.environ["ENVIRONMENT"] = "development"

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app

ADMIN = (settings.admin_seed_email, settings.admin_seed_password)
DIRECTOR = (settings.director_seed_email, settings.director_seed_password)
TEACHER = (settings.teacher_seed_email, settings.teacher_seed_password)
TRANSPORT = ("transportmanager@qmis.edu", "transport123")
CANTEEN = ("canteenmanager@qmis.edu", "canteen123")
STUDENT_PASSWORD = "Student-Test-2026"


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _login(client, email, password):
    from auth_test_helpers import login_headers

    return login_headers(client, email, password)


def _enroll(client, admin, *, first, last, mobile, parent_email, student_email, class_name="Grade 6"):
    created = client.post(
        "/api/v1/admissions",
        headers=admin,
        json={
            "first_name": first,
            "last_name": last,
            "mobile_number": mobile,
            "class_name": class_name,
            "father_name": f"{first} Parent",
            "parent_account_email": parent_email,
        },
    )
    assert created.status_code in (200, 201), created.text
    enrolled = client.post(
        f"/api/v1/admissions/{created.json()['id']}/enroll",
        headers=admin,
        json={
            "parent_account_email": parent_email,
            "parent_account_password": "Parent-Test-2026",
            "skip_student_account": False,
            "student_account_email": student_email,
            "student_account_password": STUDENT_PASSWORD,
        },
    )
    assert enrolled.status_code == 200, enrolled.text
    return enrolled.json()["student_id"]


def test_director_reads_home_fun_and_submissions(client):
    admin = _login(client, *ADMIN)
    director = _login(client, *DIRECTOR)
    student_id = _enroll(
        client,
        admin,
        first="Director",
        last="Homework",
        mobile="9000061111",
        parent_email="parent.director.lms@example.com",
        student_email="student.director.lms@example.com",
    )
    saved = client.put(
        "/api/v1/academics/home-fun",
        headers=admin,
        json=[
            {
                "id": "HF-DIR-1",
                "className": "Grade 6",
                "section": "A",
                "assignmentTitle": "Director worksheet",
                "subject": "English",
                "assignedDate": "24-12-2026",
            }
        ],
    )
    assert saved.status_code == 200, saved.text
    listed = client.get("/api/v1/academics/home-fun", headers=director)
    assert listed.status_code == 200, listed.text
    assert any(row.get("id") == "HF-DIR-1" or row.get("assignmentTitle") == "Director worksheet" for row in listed.json())

    student = _login(client, "student.director.lms@example.com", STUDENT_PASSWORD)
    # Unplaced / section-less students still cannot submit class work that requires a matching section.
    portal = client.get("/api/v1/academics/home-fun", headers=student)
    assert portal.status_code == 200, portal.text
    me = client.get("/api/v1/students/me", headers=student)
    assert me.status_code == 200, me.text
    section = str(me.json().get("section") or "").strip()
    if not section:
        assert all(str(row.get("id") or "") != "HF-DIR-1" for row in portal.json())
    submissions = client.get("/api/v1/academics/home-fun-submissions", headers=director)
    assert submissions.status_code == 200, submissions.text
    teacher_list = client.get("/api/v1/academics/home-fun", headers=_login(client, *TEACHER))
    assert teacher_list.status_code == 200, teacher_list.text
    unauth = client.get("/api/v1/academics/home-fun")
    assert unauth.status_code == 401
    assert student_id


def test_unplaced_student_does_not_receive_class_home_fun(client):
    admin = _login(client, *ADMIN)
    _enroll(
        client,
        admin,
        first="Unplaced",
        last="Learner",
        mobile="9000062222",
        parent_email="parent.unplaced.homefun@example.com",
        student_email="student.unplaced.homefun@example.com",
    )
    saved = client.put(
        "/api/v1/academics/home-fun",
        headers=admin,
        json=[
            {
                "id": "HF-UNPLACED-1",
                "className": "Grade 6",
                "section": "A",
                "assignmentTitle": "Class only worksheet",
                "subject": "Maths",
            }
        ],
    )
    assert saved.status_code == 200, saved.text
    student = _login(client, "student.unplaced.homefun@example.com", STUDENT_PASSWORD)
    me = client.get("/api/v1/students/me", headers=student)
    assert me.status_code == 200, me.text
    portal = client.get("/api/v1/academics/home-fun", headers=student)
    assert portal.status_code == 200, portal.text
    section = str(me.json().get("section") or "").strip()
    class_name = str(me.json().get("className") or "").strip()
    if not class_name or not section:
        assert all(str(row.get("id") or "") != "HF-UNPLACED-1" for row in portal.json())
    else:
        assert any(str(row.get("id") or "") == "HF-UNPLACED-1" for row in portal.json())


def test_transport_expenses_empty_collection_has_no_sample_rows(client):
    transport = _login(client, *TRANSPORT)
    listed = client.get("/api/v1/ops/transport-expenses", headers=transport)
    assert listed.status_code == 200, listed.text
    rows = listed.json()
    assert isinstance(rows, list)
    assert all(str(row.get("id") or "") not in {"FE-1001", "SE-1001", "OE-1001"} for row in rows)
    teacher = _login(client, *TEACHER)
    denied = client.get("/api/v1/ops/transport-expenses", headers=teacher)
    assert denied.status_code in (200, 403)
    if denied.status_code == 200:
        assert denied.json() == [] or all(
            str(row.get("id") or "") not in {"FE-1001", "SE-1001", "OE-1001"} for row in denied.json()
        )


def test_canteen_manager_reads_report_collections_teacher_cannot_write(client):
    canteen = _login(client, *CANTEEN)
    teacher = _login(client, *TEACHER)
    for collection in ("canteen-orders", "canteen-inventory", "canteen-requests"):
        listed = client.get(f"/api/v1/ops/{collection}", headers=canteen)
        assert listed.status_code == 200, listed.text
        assert isinstance(listed.json(), list)
        denied = client.put(f"/api/v1/ops/{collection}", headers=teacher, json=[])
        assert denied.status_code == 403, denied.text
    unauth = client.get("/api/v1/ops/canteen-orders")
    assert unauth.status_code == 401
