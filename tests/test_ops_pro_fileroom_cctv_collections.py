"""New PRO / File Room / CCTV ops collections + finance refunds bag."""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-new-collections"

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _login(client, email, password):
    r = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_new_ops_collections_round_trip(client):
    cases = [
        ("pro@qmis.edu", "pro12345", "pro-correspondence", [{"id": "PCR-1", "subject": "NOC", "status": "Open"}]),
        ("pro@qmis.edu", "pro12345", "pro-erp-handovers", [{"id": "PEH-1", "batchId": "B1", "status": "Submitted"}]),
        ("fileroom@qmis.edu", "fileroom123", "fileroom-disposals", [{"id": "FDS-1", "fileName": "Old", "status": "Scheduled"}]),
        ("cctv@qmis.edu", "cctv12345", "cctv-issues", [{"id": "CIS-1", "zone": "Gate", "status": "Open"}]),
    ]
    for email, password, col, body in cases:
        headers = _login(client, email, password)
        put = client.put(f"/api/v1/ops/{col}", headers=headers, json=body)
        assert put.status_code == 200, (col, put.text)
        got = client.get(f"/api/v1/ops/{col}", headers=headers)
        assert got.status_code == 200, (col, got.text)
        assert got.json()[0]["id"] == body[0]["id"]


def test_finance_refunds_collection_round_trip(client):
    headers = _login(client, "admin@qmis.edu", "admin123")
    put = client.put(
        "/api/v1/finance/refunds",
        headers=headers,
        json=[{"id": "REF-1", "refundAmount": 100, "status": "Requested"}],
    )
    assert put.status_code == 200, put.text
    state = client.get("/api/v1/finance/state", headers=headers)
    assert state.status_code == 200, state.text
    payload = state.json()
    refunds = (payload.get("data") or {}).get("refunds") if isinstance(payload.get("data"), dict) else None
    if refunds is None:
        refunds = payload.get("refunds") or []
    assert any(r.get("id") == "REF-1" for r in refunds), str(payload)[:500]
