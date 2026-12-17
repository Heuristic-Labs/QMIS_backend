"""Temporary credential lifecycle: expiry, single use, reissue, lockout, audit.

No password is hard-coded: temporary passwords come from the API under test and the admin from settings.
"""

import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["OTP_DEBUG"] = "true"
os.environ["JWT_SECRET"] = "test-secret-qmis-erp-phase0-local"

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.passwords import TEMP_PASSWORD_LENGTH, generate_temporary_password, password_problems
from app.main import app
from app.models import AuditLog, User

ADMIN = (settings.admin_seed_email, settings.admin_seed_password)
USERS = "/api/v1/admin/users"
NEW_PASSWORD = "Fresh-Choice-2026-q"


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _admin_headers(client):
    r = client.post("/api/v1/auth/login", json={"email": ADMIN[0], "password": ADMIN[1]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _create(client, email):
    body = {
        "role": "teacher", "firstName": "Temp", "lastName": "Cred", "email": email, "gender": "Female",
        "mobileNumber": "9876543210", "city": "Pune", "qualification": "M.Sc",
    }
    r = client.post(USERS, json=body, headers=_admin_headers(client))
    assert r.status_code in (200, 201), r.text
    return r.json()


def _login(client, email, password):
    return client.post("/api/v1/auth/login", json={"email": email, "password": password})


def _set_expiry(email, when):
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == email))
        user.temp_password_expires_at = when
        db.commit()


def _expiry(email):
    with SessionLocal() as db:
        return db.scalar(select(User).where(User.email == email)).temp_password_expires_at


def _aware(value):
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def test_generator_is_long_unique_unprefixed_and_policy_compliant():
    values = {generate_temporary_password() for _ in range(200)}
    assert len(values) == 200
    for value in values:
        assert len(value) == TEMP_PASSWORD_LENGTH >= 16
        assert not value.startswith("Qmis@")
        assert password_problems(value) == []
        assert any(c.isupper() for c in value) and any(c.islower() for c in value) and any(c.isdigit() for c in value)
    assert len({v[:4] for v in values}) > 100  # no shared prefix


def test_new_temporary_credential_has_an_expiry_and_works_until_then(client):
    created = _create(client, "exp.fresh@qmis.edu")
    expires = _aware(_expiry("exp.fresh@qmis.edu"))
    expected = datetime.now(timezone.utc) + timedelta(hours=settings.temp_password_ttl_hours)
    assert abs((expires - expected).total_seconds()) < 120
    ok = _login(client, "exp.fresh@qmis.edu", created["temporaryPassword"])
    assert ok.status_code == 200 and ok.json()["must_change_password"] is True


def test_expired_temporary_credential_cannot_authenticate(client):
    created = _create(client, "exp.dead@qmis.edu")
    temp = created["temporaryPassword"]
    _set_expiry("exp.dead@qmis.edu", datetime.now(timezone.utc) - timedelta(minutes=1))
    response = _login(client, "exp.dead@qmis.edu", temp)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "temporary_credential_expired"
    # A wrong password still looks like any other bad login: expiry is only revealed to the right password.
    wrong = _login(client, "exp.dead@qmis.edu", "Definitely-Wrong-1")
    assert wrong.json()["detail"]["code"] == "invalid_credentials"
    with SessionLocal() as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.action == "LOGIN_FAILED", AuditLog.details == "temporary_credential_expired")
        ).all()
    assert rows


def test_session_opened_before_expiry_stops_working_after_it(client):
    created = _create(client, "exp.session@qmis.edu")
    token = _login(client, "exp.session@qmis.edu", created["temporaryPassword"]).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    _set_expiry("exp.session@qmis.edu", datetime.now(timezone.utc) - timedelta(seconds=5))
    me = client.get("/api/v1/auth/me", headers=headers)
    assert me.status_code == 401 and me.json()["detail"]["code"] == "temporary_credential_expired"
    change = client.post(
        "/api/v1/auth/change-password", headers=headers,
        json={"current_password": created["temporaryPassword"], "new_password": NEW_PASSWORD},
    )
    assert change.status_code == 401  # an expired temporary credential cannot even be exchanged


def test_reissue_invalidates_previous_credential_and_restarts_expiry(client):
    created = _create(client, "exp.reissue@qmis.edu")
    first = created["temporaryPassword"]
    _set_expiry("exp.reissue@qmis.edu", datetime.now(timezone.utc) - timedelta(hours=1))
    assert _login(client, "exp.reissue@qmis.edu", first).status_code == 401
    reissue = client.post(f"{USERS}/{created['id']}/reset-password", headers=_admin_headers(client))
    assert reissue.status_code == 200, reissue.text
    second = reissue.json()["temporaryPassword"]
    assert second and second != first and reissue.json()["temporaryPasswordExpiresAt"]
    assert _login(client, "exp.reissue@qmis.edu", first).json()["detail"]["code"] == "invalid_credentials"
    ok = _login(client, "exp.reissue@qmis.edu", second)
    assert ok.status_code == 200 and ok.json()["must_change_password"] is True
    floor = datetime.now(timezone.utc) + timedelta(hours=settings.temp_password_ttl_hours - 1)
    assert _aware(_expiry("exp.reissue@qmis.edu")) > floor
    # the plaintext is never written to the audit log
    with SessionLocal() as db:
        rows = db.scalars(select(AuditLog).where(AuditLog.entity_id == created["id"])).all()
    blob = " ".join((r.details or "") + r.action for r in rows)
    assert first not in blob and second not in blob and "admin.user.reset_password" in blob


def test_password_change_consumes_the_credential_and_clears_expiry(client):
    created = _create(client, "exp.used@qmis.edu")
    token = _login(client, "exp.used@qmis.edu", created["temporaryPassword"]).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    change = client.post(
        "/api/v1/auth/change-password", headers=headers,
        json={"current_password": created["temporaryPassword"], "new_password": NEW_PASSWORD},
    )
    assert change.status_code == 200, change.text
    assert _expiry("exp.used@qmis.edu") is None
    assert _login(client, "exp.used@qmis.edu", created["temporaryPassword"]).status_code == 401  # single use
    ok = _login(client, "exp.used@qmis.edu", NEW_PASSWORD)
    assert ok.status_code == 200 and ok.json()["must_change_password"] is False


def test_stale_expiry_never_blocks_a_normal_account(client):
    created = _create(client, "exp.normal@qmis.edu")
    token = _login(client, "exp.normal@qmis.edu", created["temporaryPassword"]).json()["access_token"]
    client.post(
        "/api/v1/auth/change-password", headers={"Authorization": f"Bearer {token}"},
        json={"current_password": created["temporaryPassword"], "new_password": NEW_PASSWORD},
    )
    _set_expiry("exp.normal@qmis.edu", datetime.now(timezone.utc) - timedelta(days=30))  # stale leftover
    assert _login(client, "exp.normal@qmis.edu", NEW_PASSWORD).status_code == 200


def test_legacy_accounts_without_expiry_keep_working(client):
    created = _create(client, "exp.legacy@qmis.edu")
    _set_expiry("exp.legacy@qmis.edu", None)
    assert _login(client, "exp.legacy@qmis.edu", created["temporaryPassword"]).status_code == 200


def test_lockout_applies_to_temporary_credentials(client):
    created = _create(client, "exp.lock@qmis.edu")
    codes = [
        _login(client, "exp.lock@qmis.edu", f"Wrong-Guess-{i}-x").status_code for i in range(settings.login_max_failures)
    ]
    assert codes[-1] in (401, 429)
    locked = _login(client, "exp.lock@qmis.edu", created["temporaryPassword"])
    assert locked.status_code == 429  # even the correct temporary password is refused while locked


def test_batch_reissue_only_touches_eligible_accounts(client):
    from app.services.credential_reissue import apply_reissue, plan_reissue

    fresh = _create(client, "batch.fresh@qmis.edu")
    changed = _create(client, "batch.changed@qmis.edu")
    disabled = _create(client, "batch.disabled@qmis.edu")
    tok = _login(client, "batch.changed@qmis.edu", changed["temporaryPassword"]).json()["access_token"]
    client.post(
        "/api/v1/auth/change-password", headers={"Authorization": f"Bearer {tok}"},
        json={"current_password": changed["temporaryPassword"], "new_password": NEW_PASSWORD},
    )
    client.patch(f"{USERS}/{disabled['id']}", json={"status": "Inactive"}, headers=_admin_headers(client))
    emails = [
        "batch.fresh@qmis.edu", "batch.changed@qmis.edu", "batch.disabled@qmis.edu", "batch.missing@qmis.edu",
        settings.admin_seed_email,
    ]
    with SessionLocal() as db:
        plan = plan_reissue(db, emails, include_admins=False)
        counts = plan.counts()
        # Login-only accounts (no HR employee mapping) are treated as central administrators and excluded.
        assert counts["not_found"] == 1 and counts["eligible"] == 0 and counts["central_admin_excluded"] == 4
        with pytest.raises(ValueError):
            apply_reissue(db, plan, approval_ref="  ")
        # The accounts created through user admin have no HR row either, so include them explicitly.
        plan = plan_reissue(db, emails, include_admins=True)
        counts = plan.counts()
        assert counts["inactive"] == 1 and counts["not_found"] == 1
        assert counts["already_changed"] == 2  # the user who chose a password, and the seeded admin
        eligible = {u.email for u, _ in plan.eligible}
        assert "batch.changed@qmis.edu" not in eligible and "batch.disabled@qmis.edu" not in eligible
        records = apply_reissue(db, plan, approval_ref="test-approval-1")
    by_email = {r["loginEmail"]: r for r in records}
    assert "batch.fresh@qmis.edu" in by_email
    assert "batch.changed@qmis.edu" not in by_email and "batch.disabled@qmis.edu" not in by_email
    new_pw = by_email["batch.fresh@qmis.edu"]["temporaryPassword"]
    assert _login(client, "batch.fresh@qmis.edu", fresh["temporaryPassword"]).status_code == 401  # old one dead
    assert _login(client, "batch.fresh@qmis.edu", new_pw).json()["must_change_password"] is True
    assert _login(client, "batch.changed@qmis.edu", NEW_PASSWORD).status_code == 200  # untouched
    with SessionLocal() as db:
        assert db.scalar(select(User).where(User.email == "batch.disabled@qmis.edu")).is_active is False
        rows = db.scalars(select(AuditLog).where(AuditLog.action == "CREDENTIAL_REISSUED")).all()
    assert rows and all("test-approval-1" in (r.details or "") for r in rows)
    assert new_pw not in " ".join(r.details or "" for r in rows)
