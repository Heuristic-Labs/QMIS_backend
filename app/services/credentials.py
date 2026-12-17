"""Temporary-credential lifecycle: issue, expire, reissue.

* A temporary credential is a one-time password (``must_change_password``) with an expiry. The first
  successful password change consumes it (single use) and clears the expiry.
* After the expiry the credential cannot sign in and existing sessions made with it are refused;
  an administrator/HR must reissue it. Reissue replaces the hash, so every earlier temporary password
  stops working immediately.
* The plaintext is returned to the caller once and is never written to the audit log.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.passwords import generate_temporary_password
from app.core.security import hash_password
from app.models import User
from app.services.audit import write_audit


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


def temporary_expiry(now: datetime | None = None) -> datetime:
    return (now or datetime.now(timezone.utc)) + timedelta(hours=settings.temp_password_ttl_hours)


def stamp_temporary_expiry(user: User, now: datetime | None = None) -> None:
    """Mark ``user`` as holding a fresh temporary credential that expires after the configured lifetime."""
    user.must_change_password = True
    user.temp_password_expires_at = temporary_expiry(now)


def temporary_credential_expired(user: User, now: datetime | None = None) -> bool:
    expires = user.temp_password_expires_at
    if not user.must_change_password or expires is None:
        return False
    return _aware(expires) <= (now or datetime.now(timezone.utc))


def issue_temporary_credential(
    db: Session,
    user: User,
    *,
    actor_id=None,
    action: str = "CREDENTIAL_REISSUED",
    details: str | None = None,
    campus_id=None,
) -> str:
    """Replace the user's password with a new random temporary one. Caller commits. Returns the plaintext once."""
    temporary = generate_temporary_password()
    user.password_hash = hash_password(temporary)
    stamp_temporary_expiry(user)
    write_audit(
        db,
        action=action,
        entity_type="user",
        entity_id=str(user.id),
        actor_id=actor_id,
        campus_id=campus_id if campus_id is not None else user.campus_id,
        details=(details or "") + f" expires={user.temp_password_expires_at.isoformat()}",
    )
    return temporary
