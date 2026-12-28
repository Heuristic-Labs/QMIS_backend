"""Missing parent / student portal logins can be added after enrolment."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-enrolled-portal-logins"
os.environ["ENVIRONMENT"] = "development"

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.main import app
from app.models import Student, User
from auth_test_helpers import login_headers
from sqlalchemy import select
from tests.conftest import reset_sqlite_memory_schema

PW = "Portal-Test-2026"


@pytest.fixture()
def client():
    reset_sqlite_memory_schema()
    with TestClient(app) as test_client:
        yield test_client


def _admin(client):
    return login_headers(client, settings.admin_seed_email, settings.admin_seed_password)


def _admission(client, headers, name="Asha", class_name="Grade 8"):
    created = client.post(
        "/api/v1/admissions",
        headers=headers,
        json={"first_name": name, "mobile_number": "9000012345", "class_name": class_name},
    )
    assert created.status_code == 201, created.text
    return created.json()["id"]


def _enrolled(client, headers, **kwargs):
    admission_id = _admission(client, headers, **kwargs)
    enrolled = client.post(f"/api/v1/admissions/{admission_id}/enroll", headers=headers, json={})
    assert enrolled.status_code == 200, enrolled.text
    return admission_id


def _url(admission_id):
    return f"/api/v1/admissions/{admission_id}/portal-logins"


def test_adds_parent_and_student_logins_once(client):
    headers = _admin(client)
    admission_id = _enrolled(client, headers)
    before = client.get(_url(admission_id), headers=headers).json()
    assert before["parent_email"] is None and before["student_email"] is None
    assert before["student_login_allowed"] is True

    added = client.post(
        _url(admission_id),
        headers=headers,
        json={
            "parent_account_email": "Parent.Asha@example.com",
            "parent_account_password": PW,
            "student_account_email": "asha@example.com",
            "student_account_password": PW,
        },
    )
    assert added.status_code == 200, added.text
    body = added.json()
    assert body["parent_created"] and body["student_created"]
    assert body["parent_email"] == "parent.asha@example.com"
    assert body["student_email"] == "asha@example.com"

    with SessionLocal() as db:
        parent = db.scalar(select(User).where(User.email == "parent.asha@example.com"))
        student = db.scalar(select(Student).where(Student.parent_user_id == parent.id))
        assert student is not None and student.student_user_id is not None
    assert client.get(f"/api/v1/admissions/{admission_id}", headers=headers).json()["parent_account_email"] == "parent.asha@example.com"

    again = client.post(
        _url(admission_id), headers=headers, json={"parent_account_email": "other@example.com", "parent_account_password": PW}
    )
    assert again.status_code == 409


def test_links_sibling_to_existing_parent(client):
    headers = _admin(client)
    first = _enrolled(client, headers, name="One")
    second = _enrolled(client, headers, name="Two")
    client.post(_url(first), headers=headers, json={"parent_account_email": "family@example.com", "parent_account_password": PW})
    linked = client.post(_url(second), headers=headers, json={"parent_account_email": "family@example.com"})
    assert linked.status_code == 200, linked.text
    assert linked.json()["parent_created"] is False


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({}, 400),
        ({"parent_account_email": "not-an-email", "parent_account_password": PW}, 400),
        ({"parent_account_email": "p@example.com"}, 400),
        ({"parent_account_email": "p@example.com", "parent_account_password": "123"}, 400),
        ({"parent_account_email": settings.admin_seed_email}, 409),
        ({"student_account_email": "s@example.com"}, 400),
        ({"student_account_email": settings.admin_seed_email, "student_account_password": PW}, 409),
        ({"parent_account_email": "x@example.com", "parent_account_password": PW,
          "student_account_email": "x@example.com", "student_account_password": PW}, 400),
    ],
)
def test_rejects_invalid_logins(client, body, status):
    headers = _admin(client)
    admission_id = _enrolled(client, headers)
    assert client.post(_url(admission_id), headers=headers, json=body).status_code == status
    assert client.get(_url(admission_id), headers=headers).json()["parent_email"] is None


def test_requires_enrolment_grade_and_permission(client, monkeypatch):
    headers = _admin(client)
    pending = _admission(client, headers, name="Pending")
    assert client.get(_url(pending), headers=headers).status_code == 409

    junior = _enrolled(client, headers, name="Junior", class_name="Grade 2")
    monkeypatch.setattr(settings, "student_login_min_grade", 6)
    assert client.get(_url(junior), headers=headers).json()["student_login_allowed"] is False
    rejected = client.post(
        _url(junior), headers=headers, json={"student_account_email": "j@example.com", "student_account_password": PW}
    )
    assert rejected.status_code == 400

    teacher = login_headers(client, "teacher@qmis.edu", "teacher123")
    assert client.get(_url(junior), headers=teacher).status_code == 403
    assert client.post(_url(junior), headers=teacher, json={"parent_account_email": "t@example.com"}).status_code == 403
