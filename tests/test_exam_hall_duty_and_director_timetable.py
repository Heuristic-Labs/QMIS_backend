"""Director timetable approve + exam-hall-duties collection."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-ehd-tt"
os.environ["ENVIRONMENT"] = "development"

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from tests.conftest import reset_sqlite_memory_schema

TT = "/api/v1/academics/class-timetables"
EHD = "/api/v1/academics/exam-hall-duties"
TAL = "/api/v1/academics/teacher-allocations"


@pytest.fixture()
def client():
    reset_sqlite_memory_schema()
    with TestClient(app) as test_client:
        yield test_client


def _login(client, email: str, password: str):
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _h(client, who: str):
    mapping = {
        "admin": (settings.admin_seed_email, settings.admin_seed_password),
        "principal": (settings.principal_seed_email, settings.principal_seed_password),
        "director": (settings.director_seed_email, settings.director_seed_password),
        "coordinator": (settings.coordinator_seed_email, settings.coordinator_seed_password),
        "teacher": (settings.teacher_seed_email, settings.teacher_seed_password),
    }
    return _login(client, *mapping[who])


def _ensure_grade6(client):
    admin = _h(client, "admin")
    years = client.get("/api/v1/masters/academic-years", headers=admin).json()
    year_id = years[0]["id"] if years else None
    classes = client.get("/api/v1/masters/classes", headers=admin).json()
    row = next((c for c in classes if c.get("name") == "Grade 6"), None)
    if row is None:
        created = client.post(
            "/api/v1/masters/classes",
            json={"name": "Grade 6", "section": "A", "academic_year_id": year_id},
            headers=admin,
        )
        assert created.status_code == 201, created.text
        row = created.json()
    sections = client.get("/api/v1/masters/sections", params={"class_id": row["id"]}, headers=admin).json()
    if not any(str(s.get("name") or "").upper() == "A" for s in sections):
        made = client.post(
            "/api/v1/masters/sections",
            json={"class_id": row["id"], "name": "A"},
            headers=admin,
        )
        assert made.status_code in (201, 409), made.text
    subjects = client.get("/api/v1/masters/subjects", headers=admin).json()
    if not any(str(s.get("name") or "").lower() == "mathematics" for s in subjects):
        assert (
            client.post(
                "/api/v1/masters/subjects",
                json={"code": "MATH", "name": "Mathematics"},
                headers=admin,
            ).status_code
            in (200, 201)
        )
    # Band + allocation so coordinator/teacher scopes work.
    options = client.get("/api/v1/masters/class-teacher-options", headers=admin).json()
    coord_id = next(o["user_id"] for o in options if o["email"] == settings.coordinator_seed_email)
    assert (
        client.put(
            "/api/v1/students/coordinator-grade-bands",
            json={"userId": coord_id, "gradeFrom": 1, "gradeTo": 12},
            headers=_h(client, "principal"),
        ).status_code
        == 200
    )
    assert (
        client.put(
            TAL,
            json=[
                {
                    "employeeId": "TEA-EHD-1",
                    "email": settings.teacher_seed_email,
                    "teacherEmail": settings.teacher_seed_email,
                    "teacherName": settings.teacher_seed_email,
                    "status": "Active",
                    "mappings": [
                        {
                            "id": "MAP-EHD",
                            "className": "Grade 6",
                            "section": "A",
                            "subject": "Mathematics",
                        }
                    ],
                    "subjects": ["Mathematics"],
                    "teachingClasses": ["Grade 6"],
                }
            ],
            headers=_h(client, "principal"),
        ).status_code
        == 200
    )


def test_director_can_approve_class_timetable(client):
    _ensure_grade6(client)
    principal = _h(client, "principal")
    director = _h(client, "director")
    pending = {
        "id": "CTT-DIR-1",
        "className": "Grade 6",
        "section": "A",
        "academicYear": "2026-27",
        "term": "Term 1",
        "approvalStatus": "Pending",
        "timelines": [
            {
                "id": "TL1",
                "periodNumber": "1",
                "day": "Monday",
                "subject": "Mathematics",
                "teacher": settings.teacher_seed_email,
                "startTime": "09:00",
                "endTime": "09:45",
                "className": "Grade 6",
                "section": "A",
            }
        ],
    }
    assert client.put(TT, json=[pending], headers=principal).status_code == 200
    approved = {**pending, "approvalStatus": "Approved"}
    put = client.put(TT, json=[approved], headers=director)
    assert put.status_code == 200, put.text
    row = next(r for r in put.json() if r["id"] == "CTT-DIR-1")
    assert row["approvalStatus"] == "Approved"


def test_exam_hall_duty_coordinator_write_teacher_readonly(client):
    _ensure_grade6(client)
    coord = _h(client, "coordinator")
    teacher = _h(client, "teacher")
    duty = {
        "id": "EHD-1001",
        "dutyId": "EHD-1001",
        "examName": "Midterm Grade 6",
        "subject": "Mathematics",
        "className": "Grade 6",
        "section": "A",
        "teacherEmail": settings.teacher_seed_email,
        "teacherName": settings.teacher_seed_email,
        "examDate": "2026-12-20",
        "hallNumber": "Hall 1",
        "examStartTime": "10:30",
        "examEndTime": "12:30",
        "assignedBy": "Campus Coordinator",
    }
    put = client.put(EHD, json=[duty], headers=coord)
    assert put.status_code == 200, put.text
    assert put.json()[0]["id"] == "EHD-1001"

    listed_teacher = client.get(EHD, headers=teacher)
    assert listed_teacher.status_code == 200
    assert any(r["id"] == "EHD-1001" for r in listed_teacher.json())

    refused = client.put(EHD, json=[duty], headers=teacher)
    assert refused.status_code == 403
