"""Saving an admission requires a registration fee above zero and a fee group."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-admission-fee-required"
os.environ["ENVIRONMENT"] = "development"

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services import admissions
from auth_test_helpers import login_headers
from tests.conftest import reset_sqlite_memory_schema

BASE = {
    "first_name": "Fee",
    "mobile_number": "9000012345",
    "class_name": "Grade 5",
    "registration_fees": "5000",
    "fees_group": "Annual Fees",
}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(admissions, "REQUIRE_ADMISSION_FEES", True)
    reset_sqlite_memory_schema()
    with TestClient(app) as test_client:
        yield test_client


def _login(client):
    return login_headers(client, settings.admin_seed_email, settings.admin_seed_password)


@pytest.mark.parametrize(
    "override",
    [
        {"registration_fees": None},
        {"registration_fees": "  "},
        {"registration_fees": "0"},
        {"registration_fees": "-10"},
        {"registration_fees": "waived"},
        {"fees_group": None},
        {"fees_group": ""},
        {"fees_group": "RegFeeStatus:Paid"},
    ],
)
def test_missing_or_invalid_fees_are_rejected(client, override):
    headers = _login(client)
    body = {**BASE, **override}
    assert client.post("/api/v1/admissions", json=body, headers=headers).status_code == 400

    created = client.post("/api/v1/admissions", json=BASE, headers=headers)
    assert created.status_code == 201, created.text
    url = f"/api/v1/admissions/{created.json()['id']}"
    assert client.patch(url, json=body, headers=headers).status_code == 400
    assert client.get(url, headers=headers).json()["registration_fees"] == "5000"


def test_valid_fees_are_saved(client):
    headers = _login(client)
    body = {**BASE, "registration_fees": "₹2,500.50", "fees_group": "Tuition Fees, RegFeeStatus:Paid"}
    created = client.post("/api/v1/admissions", json=body, headers=headers)
    assert created.status_code == 201, created.text
    updated = client.patch(f"/api/v1/admissions/{created.json()['id']}", json=BASE, headers=headers)
    assert updated.status_code == 200, updated.text
