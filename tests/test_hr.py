import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-phase0-local"

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _login(client: TestClient) -> str:
    response = client.post("/api/v1/auth/login", json={"email": "hr@qmis.edu", "password": "hr12345"})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def test_hr_vertical_round_trip(client):
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}

    employees = client.put(
        "/api/v1/hr/portal/employees",
        headers=headers,
        json=[
            {
                "id": "EMP-2026-001",
                "name": "Priya Sharma",
                "email": "priya.sharma@school.com",
                "department": "Academic",
                "designation": "Senior Teacher — Mathematics",
                "status": "Active",
                "grossSalary": 65000,
            }
        ],
    )
    assert employees.status_code == 200, employees.text
    priya_portal = next(row for row in employees.json() if row["id"] == "EMP-2026-001")
    assert priya_portal["name"] == "Priya Sharma"
    listed = client.get("/api/v1/hr/employees", headers=headers)
    assert listed.status_code == 200
    priya = next(row for row in listed.json() if row["employee_code"] == "EMP-2026-001")
    assert priya["department"] == "Academic"

    document = client.post(
        "/api/v1/hr/documents",
        headers=headers,
        json={"employeeId": "EMP-2026-001", "type": "Offer Letter", "name": "Offer Letter — Priya Sharma", "status": "Verified"},
    )
    assert document.status_code == 201, document.text
    docs = client.get("/api/v1/hr/employees/EMP-2026-001/documents", headers=headers)
    assert docs.status_code == 200
    assert docs.json()[0]["type"] == "Offer Letter"

    job = client.post(
        "/api/v1/hr/jobs",
        headers=headers,
        json={"id": "JOB-2026-001", "position": "Mathematics Teacher", "status": "Open", "openings": 2},
    )
    assert job.status_code == 201, job.text
    candidate = client.post(
        "/api/v1/hr/candidates",
        headers=headers,
        json={"id": "CAN-2026-001", "jobId": "JOB-2026-001", "name": "Amit Khanna", "status": "Interview"},
    )
    assert candidate.status_code == 201, candidate.text
    onboarding = client.post(
        "/api/v1/hr/onboarding",
        headers=headers,
        json={"id": "ONB-2026-001", "employeeId": "EMP-2026-001", "overallStatus": "In Progress", "checklist": [{"label": "Offer Accepted", "status": "Completed"}]},
    )
    assert onboarding.status_code == 201, onboarding.text

    leave = client.put(
        "/api/v1/hr/leave",
        headers=headers,
        json={
            "policies": [{"id": "POL-001", "leaveType": "Casual Leave", "entitlement": 12, "active": True}],
            "requests": [{"id": "LVE-001", "employeeId": "EMP-2026-001", "leaveType": "Casual Leave", "status": "Pending", "days": 1}],
        },
    )
    assert leave.status_code == 200, leave.text
    assert leave.json()["requests"][0]["status"] == "Pending"
    approved = client.patch(
        "/api/v1/hr/leave-requests/LVE-001",
        headers=headers,
        json={"status": "Approved", "approvedBy": "HR"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "Approved"

    attendance = client.post(
        "/api/v1/hr/attendance",
        headers=headers,
        json={"id": "ATT-001", "employeeId": "EMP-2026-001", "date": "22-09-2026", "status": "Present"},
    )
    assert attendance.status_code == 201, attendance.text
    training = client.post(
        "/api/v1/hr/training",
        headers=headers,
        json={"id": "TRN-2026-001", "title": "Communication Skills", "status": "Scheduled", "participantIds": ["EMP-2026-001"]},
    )
    assert training.status_code == 201, training.text

    payroll = client.put(
        "/api/v1/hr/payroll",
        headers=headers,
        json={
            "months": [{"id": "PAY-001", "employeeId": "EMP-2026-001", "month": "June", "year": 2026, "paymentStatus": "Unpaid"}],
            "revisions": [{"id": "REV-001", "employeeId": "EMP-2026-001", "revisedGross": 65000, "status": "Approved"}],
        },
    )
    assert payroll.status_code == 200, payroll.text
    assert payroll.json()["months"][0]["paymentStatus"] == "Unpaid"

    exited = client.post(
        "/api/v1/hr/exits",
        headers=headers,
        json={"id": "EXT-2026-001", "employeeId": "EMP-2026-001", "exitType": "Resignation", "status": "Initiated"},
    )
    assert exited.status_code == 201, exited.text
    assert client.get("/api/v1/hr/exits", headers=headers).json()[0]["exitType"] == "Resignation"


def test_hr_routes_require_a_token(client):
    assert client.get("/api/v1/hr/jobs").status_code == 401
    assert client.post("/api/v1/hr/exits", json={"exitType": "Resignation"}).status_code == 401


def test_hr_employees_lists_reserved_tld_emails(client):
    """Regression: .local demo emails must not make GET /hr/employees return 500."""
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    saved = client.put(
        "/api/v1/hr/portal/employees",
        headers=headers,
        json=[
            {
                "id": "EMP-LOCAL-001",
                "name": "Local Demo",
                "email": "local.demo@demo.qmis.local",
                "department": "Academic",
                "designation": "Teacher",
                "status": "Active",
            }
        ],
    )
    assert saved.status_code == 200, saved.text
    listed = client.get("/api/v1/hr/employees", headers=headers)
    assert listed.status_code == 200, listed.text
    codes = {row["employee_code"] for row in listed.json()}
    assert "EMP-LOCAL-001" in codes
    row = next(item for item in listed.json() if item["employee_code"] == "EMP-LOCAL-001")
    assert row["email"] == "local.demo@demo.qmis.local"


def test_hr_employee_deactivate_persists_after_reload(client):
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    current = client.get("/api/v1/hr/portal/employees", headers=headers)
    assert current.status_code == 200, current.text
    rows = [row for row in current.json() if row.get("id") != "EMP-STATUS-001"]
    rows.append(
        {
            "id": "EMP-STATUS-001",
            "name": "Status Check",
            "email": "status.check@school.com",
            "department": "Academic",
            "designation": "Teacher",
            "role": "Teacher",
            "status": "Active",
        }
    )
    created = client.put("/api/v1/hr/portal/employees", headers=headers, json=rows)
    assert created.status_code == 200, created.text
    deactivated_rows = [
        {**row, "status": "Inactive"} if row.get("id") == "EMP-STATUS-001" else row
        for row in created.json()
    ]
    deactivated = client.put("/api/v1/hr/portal/employees", headers=headers, json=deactivated_rows)
    assert deactivated.status_code == 200, deactivated.text
    assert next(row for row in deactivated.json() if row["id"] == "EMP-STATUS-001")["status"] == "Inactive"
    listed = client.get("/api/v1/hr/portal/employees", headers=headers)
    assert listed.status_code == 200, listed.text
    assert next(row for row in listed.json() if row["id"] == "EMP-STATUS-001")["status"] == "Inactive"


def _add_hr_employee(*, code, email, role, user_role=None, password="Temp-Pass-99"):
    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.core.security import hash_password
    from app.models import HrEmployee, Role, User

    db = SessionLocal()
    try:
        hr = db.scalar(select(User).where(User.email == "hr@qmis.edu"))
        row = HrEmployee(
            campus_id=hr.campus_id,
            employee_code=code,
            first_name="Staff",
            last_name=code,
            email=email,
            department="Admin",
            designation=role,
            status="Active",
            role_title=role,
        )
        db.add(row)
        db.flush()
        if user_role:
            role_row = db.scalar(select(Role).where(Role.code == user_role))
            user = User(
                campus_id=hr.campus_id,
                role_id=role_row.id,
                email=email,
                password_hash=hash_password(password),
                is_active=True,
            )
            db.add(user)
            db.flush()
            row.user_id = user.id
        db.commit()
    finally:
        db.close()


def _deactivate(client, headers, employee_id):
    current = client.get("/api/v1/hr/portal/employees", headers=headers)
    assert current.status_code == 200, current.text
    rows = [
        {**row, "status": "Inactive"} if row.get("id") == employee_id else row
        for row in current.json()
    ]
    return client.put("/api/v1/hr/portal/employees", headers=headers, json=rows)


def test_hr_can_deactivate_existing_accounts_staff_without_a_login(client):
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    _add_hr_employee(code="EMP-ACC-NONE", email="acc.none@school.com", role="accountassistant")
    saved = _deactivate(client, headers, "EMP-ACC-NONE")
    assert saved.status_code == 200, saved.text
    listed = client.get("/api/v1/hr/portal/employees", headers=headers)
    assert next(row for row in listed.json() if row["id"] == "EMP-ACC-NONE")["status"] == "Inactive"
    login = client.post("/api/v1/auth/login", json={"email": "acc.none@school.com", "password": "Temp-Pass-99"})
    assert login.status_code in (400, 401, 403)


def test_hr_deactivate_blocks_existing_accounts_login(client):
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    _add_hr_employee(
        code="EMP-ACC-USER",
        email="acc.user@school.com",
        role="accountassistant",
        user_role="accountassistant",
    )
    before = client.post("/api/v1/auth/login", json={"email": "acc.user@school.com", "password": "Temp-Pass-99"})
    assert before.status_code == 200, before.text
    saved = _deactivate(client, headers, "EMP-ACC-USER")
    assert saved.status_code == 200, saved.text
    listed = client.get("/api/v1/hr/portal/employees", headers=headers)
    assert next(row for row in listed.json() if row["id"] == "EMP-ACC-USER")["status"] == "Inactive"
    after = client.post("/api/v1/auth/login", json={"email": "acc.user@school.com", "password": "Temp-Pass-99"})
    assert after.status_code in (400, 401, 403)


def test_hr_bulk_save_does_not_escalate_a_mismatched_accounts_login(client):
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    _add_hr_employee(
        code="EMP-ACC-MISMATCH",
        email="acc.mismatch@school.com",
        role="accountassistant",
        user_role="teacher",
    )
    saved = _deactivate(client, headers, "EMP-ACC-MISMATCH")
    assert saved.status_code == 200, saved.text
    me = client.post("/api/v1/auth/login", json={"email": "acc.mismatch@school.com", "password": "Temp-Pass-99"})
    assert me.status_code in (400, 401, 403)
    from sqlalchemy import select

    from app.core.database import SessionLocal
    from app.deps import role_code_for
    from app.models import User

    db = SessionLocal()
    try:
        user = db.scalar(select(User).where(User.email == "acc.mismatch@school.com"))
        assert role_code_for(db, user) == "teacher"
        assert user.is_active is False
    finally:
        db.close()


def test_hr_cannot_add_or_promote_accounts_role_from_the_register(client):
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    current = client.get("/api/v1/hr/portal/employees", headers=headers)
    assert current.status_code == 200, current.text
    created = client.put(
        "/api/v1/hr/portal/employees",
        headers=headers,
        json=[
            *current.json(),
            {
                "id": "EMP-ACC-NEW",
                "name": "New Accounts",
                "email": "acc.new@school.com",
                "department": "Admin",
                "designation": "Accountant",
                "role": "accountassistant",
                "status": "Active",
            },
        ],
    )
    assert created.status_code == 403, created.text

    staff = client.post(
        "/api/v1/hr/staff",
        headers=headers,
        json={
            "id": "EMP-TCH-PROMOTE",
            "name": "Promote Check",
            "email": "promote.check@school.com",
            "role": "teacher",
            "department": "Academic",
            "status": "Active",
        },
    )
    assert staff.status_code == 201, staff.text
    listed = client.get("/api/v1/hr/portal/employees", headers=headers).json()
    promoted = [
        {**row, "role": "accountassistant"} if row.get("id") == "EMP-TCH-PROMOTE" else row
        for row in listed
    ]
    denied = client.put("/api/v1/hr/portal/employees", headers=headers, json=promoted)
    assert denied.status_code == 403, denied.text
    again = client.get("/api/v1/hr/portal/employees", headers=headers).json()
    assert next(row for row in again if row["id"] == "EMP-TCH-PROMOTE")["role"] == "teacher"
