"""Batch reissue of temporary credentials (administrator-controlled, approval-gated).

Safety rules (enforced here, not by the caller):

* Only accounts that still hold a *temporary* credential (``must_change_password`` is true) are touched:
  a password the person has already chosen is never overwritten.
* Inactive accounts are skipped and are never reactivated.
* The central administrators (login accounts with no HR employee mapping) are excluded unless the caller
  explicitly includes them.
* Each reissue replaces the password hash (so every earlier temporary password stops working), starts a new
  expiry window and writes a ``CREDENTIAL_REISSUED`` audit row. The audit row never contains the password.
* Plaintext passwords are only returned to the caller, which is responsible for storing them securely.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import HrEmployee, User
from app.services.credentials import issue_temporary_credential


@dataclass
class ReissuePlan:
    eligible: list[tuple[User, HrEmployee | None]] = field(default_factory=list)
    skipped: dict[str, list[str]] = field(default_factory=lambda: {
        "not_found": [], "inactive": [], "already_changed": [], "central_admin_excluded": [],
    })

    def counts(self) -> dict[str, int]:
        out = {"eligible": len(self.eligible)}
        out.update({key: len(values) for key, values in self.skipped.items()})
        return out


def plan_reissue(db: Session, emails: list[str] | None, *, include_admins: bool = False) -> ReissuePlan:
    """``emails=None`` means every login that is mapped to an HR employee."""
    plan = ReissuePlan()
    hr_by_user = {row.user_id: row for row in db.scalars(select(HrEmployee).where(HrEmployee.user_id.is_not(None))).all()}
    if emails is None:
        users = list(db.scalars(select(User).where(User.id.in_(list(hr_by_user)))).all())
    else:
        wanted = sorted({e.strip().lower() for e in emails if e and e.strip()})
        users = []
        for email in wanted:
            user = db.scalar(select(User).where(User.email == email))
            if user is None:
                plan.skipped["not_found"].append(email)
            else:
                users.append(user)
    for user in sorted(users, key=lambda u: u.email):
        hr = hr_by_user.get(user.id)
        if hr is None and not include_admins:
            plan.skipped["central_admin_excluded"].append(user.email)
        elif not user.is_active:
            plan.skipped["inactive"].append(user.email)
        elif not user.must_change_password:
            plan.skipped["already_changed"].append(user.email)
        else:
            plan.eligible.append((user, hr))
    return plan


def apply_reissue(db: Session, plan: ReissuePlan, *, approval_ref: str) -> list[dict]:
    """Reissue every eligible account in one transaction. Returns delivery records (contain plaintext!)."""
    if not approval_ref.strip():
        raise ValueError("An approval reference is required to reissue credentials.")
    records: list[dict] = []
    for user, hr in plan.eligible:
        temporary = issue_temporary_credential(
            db, user, actor_id=None, action="CREDENTIAL_REISSUED", details=f"batch approval={approval_ref.strip()}"
        )
        records.append({
            "employeeCode": hr.employee_code if hr else None,
            "name": " ".join(filter(None, [getattr(hr, "first_name", None), getattr(hr, "last_name", None)])) if hr else None,
            "loginEmail": user.email,
            "temporaryPassword": temporary,
            "expiresAt": user.temp_password_expires_at.isoformat(),
        })
    db.commit()
    return records
