import secrets
from datetime import datetime, timedelta, timezone
from functools import cache

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.passwords import password_policy_message
from app.core.security import create_access_token, hash_password, verify_password
from app.deps import permission_codes_for, role_code_for
from app.models import Campus, HrEmployee, OtpChallenge, Role, User, UserProfile
from app.models.base import utcnow
from app.services import auth_guard, credentials
from app.services.audit import write_audit
from app.services.errors import fail

_PROFILE_EXTRA_KEYS = (
    "dateOfBirth",
    "bloodGroup",
    "nationality",
    "languages",
    "personalEmail",
    "emergencyContact",
    "street",
    "city",
    "state",
    "country",
    "pincode",
)

_SETTINGS_KEYS = (
    "displayName",
    "defaultLanding",
    "dateFormat",
    "currency",
    "emailAlerts",
    "smsAlerts",
    "whatsappReceipts",
    "theme",
    "language",
    "academicYear",
    "dsrCutoffHour",
    "biometricInterval",
)


def _clean_settings(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict = {}
    for key in _SETTINGS_KEYS:
        if key not in raw:
            continue
        value = raw[key]
        if isinstance(value, bool):
            cleaned[key] = value
        elif value is None:
            continue
        else:
            cleaned[key] = str(value).strip()[:200]
    return cleaned

OTP_CHALLENGE_MESSAGE = "If an account exists for this email, a one-time code has been generated."


@cache
def _dummy_hash() -> str:
    """A real bcrypt hash used to spend the same time when the account does not exist."""
    return hash_password(secrets.token_urlsafe(16))


def login(db: Session, email: str, password: str, ip: str = "unknown") -> dict:
    normalized = email.lower().strip()
    auth_guard.assert_login_allowed(normalized, ip)
    user = db.scalar(select(User).where(User.email == normalized))
    # Always run one bcrypt check so unknown and known emails take comparable time.
    password_ok = verify_password(password, user.password_hash if user else _dummy_hash())
    if user is None or not password_ok or not user.is_active:
        auth_guard.record_login_failure(db, normalized, ip)
        write_audit(db, action="LOGIN_FAILED", entity_type="user", details=normalized)
        db.commit()
        fail(401, "invalid_credentials", "Invalid email or password.")
    if credentials.temporary_credential_expired(user):
        # The password was right, but the temporary credential has lapsed: refuse and ask for a reissue.
        write_audit(
            db,
            action="LOGIN_FAILED",
            entity_type="user",
            entity_id=str(user.id),
            details="temporary_credential_expired",
        )
        db.commit()
        fail(
            401,
            "temporary_credential_expired",
            "Your temporary password has expired. Ask HR or an administrator to issue a new one.",
        )
    auth_guard.record_login_success(normalized)
    write_audit(
        db,
        action="LOGIN",
        entity_type="user",
        entity_id=str(user.id),
        actor_id=user.id,
        campus_id=user.campus_id,
    )
    db.commit()
    return _token_payload(db, user)


def start_otp(db: Session, email: str, ip: str = "unknown") -> dict:
    """Issue a one-time code. The response is identical for known and unknown emails."""
    normalized = email.lower().strip()
    auth_guard.check_otp_challenge_allowed(normalized, ip)
    user = db.scalar(select(User).where(User.email == normalized))
    body = {
        "email": normalized,
        "expires_in_minutes": settings.otp_expire_minutes,
        "message": OTP_CHALLENGE_MESSAGE,
    }
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash = hash_password(code)  # same bcrypt cost whether or not the account exists
    if user is None or not user.is_active:
        write_audit(db, action="OTP_CHALLENGE_UNKNOWN", entity_type="user", details=normalized)
        db.commit()
        return body
    now = datetime.now(timezone.utc)
    for old in db.scalars(
        select(OtpChallenge).where(OtpChallenge.email == normalized, OtpChallenge.consumed_at.is_(None))
    ).all():
        old.consumed_at = now
    db.add(
        OtpChallenge(
            email=normalized,
            code_hash=code_hash,
            expires_at=now + timedelta(minutes=settings.otp_expire_minutes),
        )
    )
    write_audit(
        db,
        action="OTP_CHALLENGE",
        entity_type="user",
        entity_id=str(user.id),
        actor_id=user.id,
        campus_id=user.campus_id,
    )
    db.commit()
    # Development convenience only; never disclosed unless ENVIRONMENT=development and OTP_DEBUG=true.
    if settings.otp_debug_enabled:
        body["debug_code"] = code
    return body


def _otp_failed(db: Session, normalized: str, ip: str) -> None:
    auth_guard.record_otp_failure(db, normalized, ip)
    write_audit(db, action="OTP_FAILED", entity_type="user", details=normalized)
    db.commit()
    fail(401, "invalid_otp", "The code is invalid or expired.")


def verify_otp(db: Session, email: str, code: str, ip: str = "unknown") -> dict:
    normalized = email.lower().strip()
    auth_guard.assert_otp_verify_allowed(normalized, ip)
    now = datetime.now(timezone.utc)
    challenge = db.scalar(
        select(OtpChallenge)
        .where(OtpChallenge.email == normalized, OtpChallenge.consumed_at.is_(None))
        .order_by(OtpChallenge.created_at.desc())
    )
    if challenge is None:
        verify_password(code, _dummy_hash())  # keep timing comparable
        _otp_failed(db, normalized, ip)
    expires = challenge.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < now or not verify_password(code, challenge.code_hash):
        _otp_failed(db, normalized, ip)
    user = db.scalar(select(User).where(User.email == normalized))
    if user is None or not user.is_active:
        _otp_failed(db, normalized, ip)
    auth_guard.record_otp_success(normalized)
    challenge.consumed_at = now
    write_audit(
        db,
        action="OTP_VERIFIED",
        entity_type="user",
        entity_id=str(user.id),
        actor_id=user.id,
        campus_id=user.campus_id,
    )
    db.commit()
    return _token_payload(db, user)


def change_password(
    db: Session, user: User, current_password: str, new_password: str, ip: str = "unknown"
) -> dict:
    # A stolen token must not allow unlimited guessing of the current password.
    auth_guard.assert_login_allowed(user.email, ip)
    if not verify_password(current_password, user.password_hash):
        auth_guard.record_login_failure(db, user.email, ip)
        write_audit(
            db,
            action="PASSWORD_CHANGE_FAILED",
            entity_type="user",
            entity_id=str(user.id),
            actor_id=user.id,
            campus_id=user.campus_id,
        )
        db.commit()
        fail(401, "invalid_credentials", "Current password is incorrect.")
    if current_password == new_password:
        fail(422, "same_password", "Pick a new password that is different from the current one.")
    policy_message = password_policy_message(new_password, email=user.email)
    if policy_message:
        fail(422, "weak_password", policy_message)
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    user.temp_password_expires_at = None  # the temporary credential is consumed (single use)
    write_audit(
        db,
        action="PASSWORD_CHANGED",
        entity_type="user",
        entity_id=str(user.id),
        actor_id=user.id,
        campus_id=user.campus_id,
    )
    db.commit()
    return {"ok": True, "must_change_password": False}


def _display_name_for_user(db: Session, user: User) -> str:
    """Prefer HR employee name, then self profile, else a readable email local-part."""
    hr = db.scalar(
        select(HrEmployee).where(
            HrEmployee.campus_id == user.campus_id,
            HrEmployee.user_id == user.id,
        )
    )
    if hr is None:
        hr = db.scalar(
            select(HrEmployee).where(
                HrEmployee.campus_id == user.campus_id,
                HrEmployee.email == (user.email or "").lower(),
            )
        )
    if hr is not None:
        full = f"{hr.first_name or ''} {hr.last_name or ''}".strip()
        if full:
            return full
    profile = db.scalar(select(UserProfile).where(UserProfile.user_id == user.id))
    if profile is not None:
        full = " ".join(
            part for part in (profile.first_name, profile.middle_name, profile.last_name) if part
        ).strip()
        if full:
            return full
    local = (user.email or "Staff").split("@", 1)[0].replace(".", " ").replace("_", " ").strip()
    return local.title() if local else "Staff"


def me_payload(db: Session, user: User) -> dict:
    role = db.get(Role, user.role_id)
    campus = db.get(Campus, user.campus_id)
    full_name = _display_name_for_user(db, user)
    return {
        "id": user.id,
        "email": user.email,
        "full_name": full_name,
        "name": full_name,
        "role": role.code if role else "",
        "role_name": role.name if role else "",
        "campus": {
            "id": campus.id,
            "code": campus.code,
            "name": campus.name,
            "city": campus.city,
        }
        if campus
        else None,
        "permissions": permission_codes_for(db, user),
        "must_change_password": user.must_change_password,
        "is_active": user.is_active,
    }


def _split_full_name(full_name: str) -> tuple[str, str]:
    parts = [part for part in str(full_name or "").strip().split() if part]
    if not parts:
        return ("Staff", "User")
    if len(parts) == 1:
        return (parts[0][:120], "User")
    return (parts[0][:120], " ".join(parts[1:])[:120])


def _profile_payload(user: User, profile: UserProfile | None) -> dict:
    extra = dict(profile.extra or {}) if profile is not None else {}
    full_name = ""
    if profile is not None:
        full_name = " ".join(
            part for part in (profile.first_name, profile.middle_name, profile.last_name) if part
        ).strip()
    return {
        "email": user.email,
        "fullName": full_name,
        "staffCode": profile.staff_code if profile is not None else "",
        "gender": profile.gender if profile is not None else "",
        "phone": profile.mobile_number if profile is not None else "",
        "dateOfBirth": str(extra.get("dateOfBirth") or ""),
        "bloodGroup": str(extra.get("bloodGroup") or ""),
        "nationality": str(extra.get("nationality") or ""),
        "languages": str(extra.get("languages") or ""),
        "personalEmail": str(extra.get("personalEmail") or ""),
        "emergencyContact": str(extra.get("emergencyContact") or ""),
        "street": str(extra.get("street") or ""),
        "city": str(extra.get("city") or ""),
        "state": str(extra.get("state") or ""),
        "country": str(extra.get("country") or ""),
        "pincode": str(extra.get("pincode") or ""),
        "settings": _clean_settings(extra.get("workspaceSettings")),
    }


def _ensure_self_profile(db: Session, user: User) -> UserProfile:
    profile = db.scalar(select(UserProfile).where(UserProfile.user_id == user.id))
    if profile is not None:
        return profile
    local = (user.email or "staff").split("@", 1)[0].upper().replace(".", "")[:12] or "STAFF"
    staff_code = f"SELF-{local}"
    taken = db.scalar(select(UserProfile.id).where(UserProfile.staff_code == staff_code))
    if taken is not None:
        staff_code = f"SELF-{str(user.id).replace('-', '')[:10].upper()}"
    first_name, last_name = _split_full_name((user.email or "Staff").split("@", 1)[0].replace(".", " ").title())
    profile = UserProfile(
        user_id=user.id,
        campus_id=user.campus_id,
        staff_code=staff_code,
        first_name=first_name,
        middle_name="",
        last_name=last_name,
        gender="",
        mobile_number="",
        extra={},
        created_by=user.id,
    )
    db.add(profile)
    db.flush()
    return profile


def get_my_profile(db: Session, user: User) -> dict:
    profile = db.scalar(select(UserProfile).where(UserProfile.user_id == user.id))
    return _profile_payload(user, profile)


def update_my_profile(db: Session, user: User, changes: dict) -> dict:
    """Self-service update of the signed-in user's profile. Creates a profile row if missing."""
    profile = _ensure_self_profile(db, user)
    if "fullName" in changes and changes["fullName"] is not None:
        first_name, last_name = _split_full_name(changes["fullName"])
        profile.first_name = first_name
        profile.middle_name = ""
        profile.last_name = last_name
    if "gender" in changes and changes["gender"] is not None:
        profile.gender = str(changes["gender"]).strip()[:24]
    if "phone" in changes and changes["phone"] is not None:
        profile.mobile_number = str(changes["phone"]).strip()[:32]
    extra = dict(profile.extra or {})
    for key in _PROFILE_EXTRA_KEYS:
        if key in changes and changes[key] is not None:
            text = str(changes[key]).strip()[:500]
            if text:
                extra[key] = text
            else:
                extra.pop(key, None)
    if "settings" in changes and changes["settings"] is not None:
        merged = dict(extra.get("workspaceSettings") or {})
        merged.update(_clean_settings(changes["settings"]))
        extra["workspaceSettings"] = merged
        # Keep display name on the profile row when settings include it.
        display_name = merged.get("displayName")
        if display_name:
            first_name, last_name = _split_full_name(str(display_name))
            profile.first_name = first_name
            profile.middle_name = ""
            profile.last_name = last_name
    profile.extra = extra
    profile.updated_at = utcnow()

    # Keep the linked HR employee phone/name in sync when one exists for this login.
    employee = db.scalar(
        select(HrEmployee).where(
            HrEmployee.campus_id == user.campus_id,
            HrEmployee.email == user.email,
        )
    )
    if employee is not None:
        if "fullName" in changes and changes["fullName"] is not None:
            first_name, last_name = _split_full_name(changes["fullName"])
            employee.first_name = first_name
            employee.last_name = last_name
        if "phone" in changes and changes["phone"] is not None:
            employee.phone = str(changes["phone"]).strip()[:32] or employee.phone

    write_audit(
        db,
        action="PROFILE_UPDATED",
        entity_type="user",
        entity_id=str(user.id),
        actor_id=user.id,
        campus_id=user.campus_id,
        details=profile.staff_code,
    )
    db.commit()
    db.refresh(profile)
    return _profile_payload(user, profile)


def _token_payload(db: Session, user: User) -> dict:
    role = role_code_for(db, user)
    full_name = _display_name_for_user(db, user)
    return {
        "access_token": create_access_token(user_id=str(user.id), role=role),
        "token_type": "bearer",
        "role": role,
        "must_change_password": user.must_change_password,
        "user": {
            "id": str(user.id),
            "email": user.email,
            "role": role,
            "full_name": full_name,
            "name": full_name,
            "must_change_password": user.must_change_password,
        },
    }
