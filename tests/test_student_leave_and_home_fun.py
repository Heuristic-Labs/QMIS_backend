"""Student leave and Home Fun submissions — dedicated academics routes, sqlite memory only."""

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
TEACHER = (settings.teacher_seed_email, settings.teacher_seed_password)
PARENT_EMAIL = "parent.student.leave.homefun@example.com"
PARENT_PASSWORD = "Parent-Test-2026"
STUDENT_EMAIL = "student.leave.homefun@example.com"
STUDENT_PASSWORD = "Student-Test-2026"
OTHER_PARENT = "parent.other.leave.homefun@example.com"
OTHER_STUDENT = "student.other.leave.homefun@example.com"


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
            "parent_account_password": PARENT_PASSWORD,
            "skip_student_account": False,
            "student_account_email": student_email,
            "student_account_password": STUDENT_PASSWORD,
        },
    )
    assert enrolled.status_code == 200, enrolled.text
    return enrolled.json()["student_id"]


def test_student_leave_apply_review_and_ownership(client):
    admin = _login(client, *ADMIN)
    student_id = _enroll(
        client,
        admin,
        first="Leave",
        last="Learner",
        mobile="9000051111",
        parent_email=PARENT_EMAIL,
        student_email=STUDENT_EMAIL,
    )
    other_id = _enroll(
        client,
        admin,
        first="Other",
        last="Learner",
        mobile="9000052222",
        parent_email=OTHER_PARENT,
        student_email=OTHER_STUDENT,
    )
    student = _login(client, STUDENT_EMAIL, STUDENT_PASSWORD)
    parent = _login(client, PARENT_EMAIL, PARENT_PASSWORD)
    other = _login(client, OTHER_STUDENT, STUDENT_PASSWORD)
    teacher = _login(client, *TEACHER)

    created = client.post(
        "/api/v1/academics/student-leave",
        headers=student,
        json={
            "leaveType": "Sick Leave",
            "fromDate": "2026-12-24",
            "toDate": "2026-12-25",
            "reason": "Fever and rest advised.",
        },
    )
    assert created.status_code == 201, created.text
    leave_id = created.json()["id"]
    assert created.json()["status"] == "Pending"
    assert created.json()["studentId"] == student_id

    listed = client.get("/api/v1/academics/student-leave", headers=student)
    assert listed.status_code == 200
    assert any(row["id"] == leave_id for row in listed.json())

    parent_listed = client.get("/api/v1/academics/student-leave", headers=parent)
    assert any(row["id"] == leave_id for row in parent_listed.json())

    other_listed = client.get("/api/v1/academics/student-leave", headers=other)
    assert all(row["id"] != leave_id for row in other_listed.json())

    steal = client.post(
        "/api/v1/academics/student-leave",
        headers=other,
        json={
            "studentId": student_id,
            "leaveType": "Casual Leave",
            "fromDate": "2026-12-26",
            "toDate": "2026-12-26",
            "reason": "Should not apply for another student.",
        },
    )
    assert steal.status_code == 403

    student_decide = client.patch(
        f"/api/v1/academics/student-leave/{leave_id}",
        headers=student,
        json={"status": "Approved"},
    )
    assert student_decide.status_code == 403

    staff_leave = client.post(
        "/api/v1/leave-requests",
        headers=student,
        json={
            "leaveType": "Sick Leave",
            "fromDate": "2026-12-24",
            "toDate": "2026-12-25",
            "reason": "Must stay on the student leave workflow.",
        },
    )
    assert staff_leave.status_code in {403, 422}

    missing_note = client.patch(
        f"/api/v1/academics/student-leave/{leave_id}",
        headers=admin,
        json={"status": "Rejected"},
    )
    assert missing_note.status_code == 422

    decided = client.patch(
        f"/api/v1/academics/student-leave/{leave_id}",
        headers=admin,
        json={"status": "Approved", "reviewNote": "Approved for recovery."},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "Approved"

    again = client.patch(
        f"/api/v1/academics/student-leave/{leave_id}",
        headers=admin,
        json={"status": "Rejected", "reviewNote": "Too late."},
    )
    assert again.status_code == 409

    # Generic academics replace must not expose or wipe the dedicated collection.
    generic = client.get("/api/v1/academics/student-leave-records", headers=admin)
    assert generic.status_code == 404

    teacher_list = client.get("/api/v1/academics/student-leave", headers=teacher)
    assert teacher_list.status_code == 200

    admin_apply = client.post(
        "/api/v1/academics/student-leave",
        headers=admin,
        json={
            "studentId": other_id,
            "leaveType": "Personal Leave",
            "fromDate": "2026-12-28",
            "toDate": "2026-12-28",
            "reason": "Family function recorded by administration.",
        },
    )
    assert admin_apply.status_code == 201, admin_apply.text


def test_home_fun_submission_persist_and_review(client):
    admin = _login(client, *ADMIN)
    student_id = _enroll(
        client,
        admin,
        first="HomeFun",
        last="Learner",
        mobile="9000053333",
        parent_email="parent.homefun.only@example.com",
        student_email="student.homefun.only@example.com",
    )
    student = _login(client, "student.homefun.only@example.com", STUDENT_PASSWORD)
    assignment = client.put(
        "/api/v1/academics/home-fun",
        headers=admin,
        json=[
            {
                "id": "HF-TEST-1",
                "className": "Grade 6",
                "section": "",
                "assignmentTitle": "Holiday worksheet",
                "dueDate": "2027-01-10",
                "subject": "English",
            }
        ],
    )
    assert assignment.status_code == 200, assignment.text

    submitted = client.post(
        "/api/v1/academics/home-fun-submissions",
        headers=student,
        json={
            "assignmentId": "HF-TEST-1",
            "fileName": "worksheet.pdf",
            "fileSize": "12 KB",
            "additionalNote": "Completed.",
        },
    )
    assert submitted.status_code == 201, submitted.text
    submission_id = submitted.json()["id"]
    assert submitted.json()["studentId"] == student_id
    assert submitted.json()["reviewStatus"] == "Pending"

    listed = client.get(
        "/api/v1/academics/home-fun-submissions?assignmentId=HF-TEST-1",
        headers=student,
    )
    assert listed.status_code == 200
    assert any(row["id"] == submission_id for row in listed.json())

    reviewed = client.patch(
        f"/api/v1/academics/home-fun-submissions/{submission_id}",
        headers=admin,
        json={"reviewNote": "Well done."},
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["reviewStatus"] == "Reviewed"

    locked = client.post(
        "/api/v1/academics/home-fun-submissions",
        headers=student,
        json={"assignmentId": "HF-TEST-1", "fileName": "again.pdf"},
    )
    assert locked.status_code == 409
