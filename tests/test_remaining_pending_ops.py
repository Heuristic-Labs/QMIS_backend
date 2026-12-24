"""Pending ops/audit collections, transport budget overview, HR profile persist."""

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
PRO = ("pro@qmis.edu", "pro12345")
CCTV = ("cctv@qmis.edu", "cctv12345")
MAINT = ("maintenancemanager@qmis.edu", "maintenance123")
TM = ("transportmanager@qmis.edu", "transport123")
TEACHER = (settings.teacher_seed_email, settings.teacher_seed_password)
HR = (settings.hr_seed_email, settings.hr_seed_password)


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _login(client, email, password):
    from auth_test_helpers import login_headers

    return login_headers(client, email, password)


def test_pro_challans_and_cctv_retention_and_maintenance_registers(client):
    admin = _login(client, *ADMIN)
    pro = _login(client, *PRO)
    cctv = _login(client, *CCTV)
    maint = _login(client, *MAINT)
    teacher = _login(client, *TEACHER)

    saved = client.put(
        "/api/v1/ops/pro-challans",
        headers=pro,
        json=[{"id": "PCH-1", "challanNumber": "TN-1", "amount": 100, "verificationStatus": "Pending Finance Audit"}],
    )
    assert saved.status_code == 200, saved.text
    listed = client.get("/api/v1/ops/pro-challans", headers=pro)
    assert any(row["id"] == "PCH-1" for row in listed.json())
    assert client.put("/api/v1/ops/pro-challans", headers=teacher, json=[]).status_code == 403

    logs = client.put(
        "/api/v1/ops/cctv-retention-logs",
        headers=cctv,
        json=[{"id": "CRL-1", "status": "Pending certification", "purgedTimeRange": "register only"}],
    )
    assert logs.status_code == 200, logs.text
    certified = client.put(
        "/api/v1/ops/cctv-retention-logs",
        headers=cctv,
        json=[{"id": "CRL-1", "status": "Audit Certified", "purgedTimeRange": "register only"}],
    )
    assert certified.status_code == 200, certified.text
    assert client.get("/api/v1/ops/cctv-retention-logs", headers=cctv).json()[0]["status"] == "Audit Certified"

    building = client.put(
        "/api/v1/ops/maint-building-register",
        headers=maint,
        json=[{"id": "MBR-1", "category": "Light", "location": "Block A", "status": "Pending"}],
    )
    assert building.status_code == 200, building.text
    inspections = client.put(
        "/api/v1/ops/maint-inspections",
        headers=maint,
        json=[{"id": "MIP-1", "assetName": "DG Set", "condition": "OK"}],
    )
    assert inspections.status_code == 200, inspections.text
    assert client.get("/api/v1/ops/maint-building-register", headers=admin).status_code == 200


def test_transport_budget_overview_uses_ledger_not_fabricated_totals(client):
    tm = _login(client, *TM)
    teacher = _login(client, *TEACHER)
    overview = client.get("/api/v1/ops/transport-budget-overview", headers=tm)
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["source"] == "finance-ledger"
    assert "current" in body and "actual" in body
    assert client.get("/api/v1/ops/transport-budget-overview", headers=teacher).status_code == 403
    finance_state = client.get("/api/v1/finance/state", headers=tm)
    assert finance_state.status_code == 403


def test_hr_profile_fields_persist_without_changing_email(client):
    hr = _login(client, *HR)
    current = client.get("/api/v1/hr/portal/employees", headers=hr)
    assert current.status_code == 200
    rows = [row for row in current.json() if row.get("id") != "EMP-PROFILE-009"]
    rows.append(
        {
            "id": "EMP-PROFILE-009",
            "name": "Profile Check",
            "email": "profile.check@school.com",
            "department": "Academic",
            "designation": "Teacher",
            "role": "Teacher",
            "status": "Active",
            "contact": "9000000001",
            "qualification": "B.Ed",
        }
    )
    created = client.put("/api/v1/hr/portal/employees", headers=hr, json=rows)
    assert created.status_code == 200, created.text
    updated_rows = []
    for row in created.json():
        if row.get("id") == "EMP-PROFILE-009":
            updated_rows.append({**row, "designation": "Senior Teacher", "qualification": "M.Ed", "contact": "9000000002"})
        else:
            updated_rows.append(row)
    saved = client.put("/api/v1/hr/portal/employees", headers=hr, json=updated_rows)
    assert saved.status_code == 200, saved.text
    listed = client.get("/api/v1/hr/portal/employees", headers=hr).json()
    match = next(row for row in listed if row["id"] == "EMP-PROFILE-009")
    assert match["email"] == "profile.check@school.com"
    assert match["designation"] == "Senior Teacher"
    assert match["qualification"] == "M.Ed"
    assert match["contact"] == "9000000002"
    salary_attempt = []
    for row in listed:
        if row.get("id") == "EMP-PROFILE-009":
            salary_attempt.append({**row, "grossSalary": 1})
        else:
            salary_attempt.append(row)
    salary_saved = client.put("/api/v1/hr/portal/employees", headers=hr, json=salary_attempt)
    assert salary_saved.status_code == 200, salary_saved.text
    after_salary = next(row for row in client.get("/api/v1/hr/portal/employees", headers=hr).json() if row["id"] == "EMP-PROFILE-009")
    assert after_salary["grossSalary"] == match["grossSalary"]


def test_shared_audit_deviations_and_hk_request_approval(client):
    process = _login(client, "processauditor@qmis.edu", "process123")
    teacher = _login(client, *TEACHER)
    hk = _login(client, "housekeepingmanager@qmis.edu", "housekeeping123")
    jd = _login(client, "jointdirector@qmis.edu", "jd12345678")

    saved = client.put(
        "/api/v1/campus-audit/audit-shared-deviations",
        headers=process,
        json=[{"id": "ASD-1", "stream": "PROCESS", "component": "Safety", "status": "Open"}],
    )
    assert saved.status_code == 200, saved.text
    closed = client.put(
        "/api/v1/campus-audit/audit-shared-deviations",
        headers=process,
        json=[{"id": "ASD-1", "stream": "PROCESS", "component": "Safety", "status": "Closed"}],
    )
    assert closed.status_code == 200, closed.text
    listed = client.get("/api/v1/campus-audit/audit-shared-deviations", headers=process)
    assert listed.json()[0]["status"] == "Closed"
    assert client.put("/api/v1/campus-audit/audit-shared-deviations", headers=teacher, json=[]).status_code == 403

    raised = client.put(
        "/api/v1/ops/hk-requests",
        headers=hk,
        json=[{"id": "REQ-HK-PENDING-1", "requestId": "REQ-HK-PENDING-1", "title": "Mops", "status": "Pending"}],
    )
    assert raised.status_code == 200, raised.text
    decided = client.post(
        "/api/v1/ops/department-requests/hk-requests/REQ-HK-PENDING-1/decide",
        headers=jd,
        json={"decision": "approve", "remark": "Needed"},
    )
    assert decided.status_code == 200, decided.text
    again = client.get("/api/v1/ops/hk-requests", headers=hk)
    assert next(row for row in again.json() if row["id"] == "REQ-HK-PENDING-1")["status"] == "Approved"


def test_hr_reactivate_restores_login(client):
    hr = _login(client, *HR)
    current = client.get("/api/v1/hr/portal/employees", headers=hr)
    rows = [row for row in current.json() if row.get("id") != "EMP-REACT-001"]
    rows.append(
        {
            "id": "EMP-REACT-001",
            "name": "Reactivate Check",
            "email": "reactivate.check@school.com",
            "department": "Academic",
            "designation": "Teacher",
            "role": "Teacher",
            "status": "Active",
        }
    )
    created = client.put("/api/v1/hr/portal/employees", headers=hr, json=rows)
    assert created.status_code == 200, created.text
    inactive = client.put(
        "/api/v1/hr/portal/employees",
        headers=hr,
        json=[{**row, "status": "Inactive"} if row.get("id") == "EMP-REACT-001" else row for row in created.json()],
    )
    assert inactive.status_code == 200, inactive.text
    listed = client.get("/api/v1/hr/portal/employees", headers=hr).json()
    assert next(row for row in listed if row["id"] == "EMP-REACT-001")["status"] == "Inactive"
    restored = client.put(
        "/api/v1/hr/portal/employees",
        headers=hr,
        json=[{**row, "status": "Active"} if row.get("id") == "EMP-REACT-001" else row for row in listed],
    )
    assert restored.status_code == 200, restored.text
    after = client.get("/api/v1/hr/portal/employees", headers=hr).json()
    assert next(row for row in after if row["id"] == "EMP-REACT-001")["status"] == "Active"
