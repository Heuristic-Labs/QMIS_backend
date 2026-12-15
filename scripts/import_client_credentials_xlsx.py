"""Import Queen Mira client credential Excel into the configured database.

Uses the Temporary Password column as-is (does not regenerate passwords).
Upserts hr_employees + users, sets must_change_password=True, preserves @qmis.edu demos.

Examples:
  python scripts/import_client_credentials_xlsx.py --dry-run
  python scripts/import_client_credentials_xlsx.py --from-env
"""

from __future__ import annotations

import argparse
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT))

DEFAULT_XLSX = REPO_ROOT / "Queen_Mira_Staff_Login_Credentials_CLIENT (2) (2).xlsx"


def _looks_live(url: str) -> bool:
    lowered = (url or "").lower()
    if "sqlite" in lowered and ":memory:" not in lowered:
        return False
    if ":memory:" in lowered:
        return False
    return "postgres" in lowered or "mysql" in lowered or "mssql" in lowered


def _load_dotenv() -> dict[str, str]:
    vals: dict[str, str] = {}
    env_path = BACKEND_ROOT / ".env"
    if not env_path.is_file():
        return vals
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        vals[key.strip()] = value.strip().strip('"').strip("'")
    return vals


def load_xlsx_roster(path: Path) -> list[dict]:
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb[wb.sheetnames[0]]
    headers = [str(c.value or "").strip() for c in next(ws.iter_rows(min_row=1, max_row=1))]
    col = {h: i for i, h in enumerate(headers) if h}

    required = [
        "Employee ID",
        "Name",
        "Designation",
        "Role",
        "Login Email",
        "Temporary Password",
    ]
    missing = [name for name in required if name not in col]
    if missing:
        raise SystemExit(f"Missing columns in {path.name}: {missing}")

    rows: list[dict] = []
    for raw in ws.iter_rows(min_row=2, values_only=True):
        emp = str(raw[col["Employee ID"]] or "").strip()
        if not emp.startswith("EMP-QMIS-"):
            continue
        email = str(raw[col["Login Email"]] or "").strip().lower()
        role = str(raw[col["Role"]] or "").strip().lower().replace(" ", "").replace("_", "")
        password = str(raw[col["Temporary Password"]] or "").strip()
        rows.append(
            {
                "employee_id": emp,
                "name": str(raw[col["Name"]] or "").strip(),
                "designation": str(raw[col["Designation"]] or "").strip(),
                "role": role,
                "email": email,
                "password": password,
            }
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xlsx", type=Path, default=DEFAULT_XLSX)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--from-env", action="store_true", help="Use DATABASE_URL from backend/.env")
    parser.add_argument("--database-url", default="")
    parser.add_argument(
        "--i-understand-live",
        action="store_true",
        help="Required for non-SQLite targets",
    )
    parser.add_argument(
        "--write-credentials",
        type=Path,
        default=None,
        help="Optional JSON handoff copy under local/credentials/",
    )
    args = parser.parse_args()

    os.environ.setdefault("ENVIRONMENT", "development")
    os.environ["SMTP_HOST"] = ""
    os.environ["WHATSAPP_API_URL"] = ""
    os.environ["WHATSAPP_API_TOKEN"] = ""
    os.environ["INTEGRATIONS_MODE"] = ""

    if args.from_env or not args.database_url:
        db_url = _load_dotenv().get("DATABASE_URL") or ""
        if not db_url:
            raise SystemExit("DATABASE_URL missing (pass --database-url or set backend/.env)")
    else:
        db_url = args.database_url

    live = _looks_live(db_url)
    if live and not args.i_understand_live:
        print("Refusing non-SQLite URL without --i-understand-live", file=sys.stderr)
        return 2

    os.environ["DATABASE_URL"] = db_url

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from app.core.config import settings
    from app.core.security import hash_password, verify_password
    from app.models import HrEmployee, User, UserProfile
    from app.models.base import Base
    from app.services.audit import write_audit
    from app.services.seed import seed_reference_data
    from app.services.staff_login_provision import (
        NewCredential,
        campus_by_code,
        is_valid_login_email,
        split_name,
        write_credential_handoff,
    )
    from scripts.replace_staff_logins_from_csv import ensure_roles_and_permissions

    settings.database_url = db_url
    settings.smtp_host = ""
    settings.whatsapp_api_url = ""
    settings.whatsapp_api_token = ""
    settings.integrations_mode = ""

    if not args.xlsx.is_file():
        raise SystemExit(f"Excel not found: {args.xlsx}")

    roster = load_xlsx_roster(args.xlsx)
    print(f"Loaded {len(roster)} EMP-QMIS rows from {args.xlsx.name}")
    print(f"Target: {'live' if live else 'sqlite'} | dry_run={args.dry_run}")

    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    engine = create_engine(db_url, connect_args=connect_args)
    if not live:
        Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    created: list[NewCredential] = []
    replaced: list[NewCredential] = []
    skipped: list[str] = []
    role_counts: Counter[str] = Counter()

    with SessionLocal() as db:
        if not live:
            seed_reference_data(db)
        campus = campus_by_code(db)
        if campus is None:
            print("Campus QMIS-MDU missing.", file=sys.stderr)
            return 1

        roles_by_code = ensure_roles_and_permissions(db)

        for item in roster:
            role_code = item["role"]
            email = item["email"]
            password = item["password"]
            role_counts[role_code or "EMPTY"] += 1

            if not role_code:
                skipped.append(f"{item['employee_id']}: empty role")
                continue
            if role_code not in roles_by_code:
                skipped.append(f"{item['employee_id']}: unknown role {role_code!r}")
                continue
            if not is_valid_login_email(email):
                skipped.append(f"{item['employee_id']}: invalid email {email!r}")
                continue
            if email.endswith("@qmis.edu"):
                skipped.append(f"{item['employee_id']}: refuses demo @qmis.edu")
                continue
            if not password or len(password) < 8:
                skipped.append(f"{item['employee_id']}: missing/short temporary password")
                continue

            first, last = split_name(item["name"])
            by_code = db.scalar(
                select(HrEmployee).where(
                    HrEmployee.campus_id == campus.id,
                    HrEmployee.employee_code == item["employee_id"],
                )
            )
            by_email = db.scalar(select(HrEmployee).where(HrEmployee.email == email))
            if by_code and by_email and by_code.id != by_email.id:
                skipped.append(
                    f"{item['employee_id']}: employee_code/email conflict "
                    f"({by_code.employee_code} vs {by_email.employee_code})"
                )
                continue

            if args.dry_run:
                existing = db.scalar(select(User).where(User.email == email))
                cred = NewCredential(
                    employee_id=item["employee_id"],
                    name=item["name"],
                    role=role_code,
                    login_username=email,
                    temporary_password="(dry-run-not-written)",
                    must_change_password=True,
                )
                (replaced if existing else created).append(cred)
                continue

            row = by_code or by_email
            if row is None:
                row = HrEmployee(
                    campus_id=campus.id,
                    employee_code=item["employee_id"],
                    first_name=first,
                    last_name=last,
                    email=email,
                    designation=item["designation"] or None,
                    role_title=role_code,
                    status="Active",
                    employment_type="Full Time",
                    category="Admin",
                )
                db.add(row)
                db.flush()
            else:
                row.first_name = first
                row.last_name = last
                row.email = email
                row.designation = item["designation"] or row.designation
                row.role_title = role_code
                row.status = "Active"
                db.flush()

            existing = db.scalar(select(User).where(User.email == email))
            if existing is not None:
                profile = db.scalar(select(UserProfile).where(UserProfile.user_id == existing.id))
                if profile is not None:
                    db.delete(profile)
                    db.flush()
                existing.role_id = roles_by_code[role_code].id
                existing.password_hash = hash_password(password)
                existing.is_active = True
                existing.must_change_password = True
                existing.campus_id = campus.id
                db.flush()
                row.user_id = existing.id
                write_audit(
                    db,
                    action="STAFF_LOGIN_CREDENTIALS_IMPORTED",
                    entity_type="hr_employee",
                    entity_id=str(row.id),
                    campus_id=campus.id,
                    details=f"{item['employee_id']} role={role_code} email={email} source=client_xlsx",
                )
                replaced.append(
                    NewCredential(
                        employee_id=item["employee_id"],
                        name=item["name"],
                        role=role_code,
                        login_username=email,
                        temporary_password=password,
                        must_change_password=True,
                    )
                )
            else:
                user = User(
                    campus_id=campus.id,
                    role_id=roles_by_code[role_code].id,
                    email=email,
                    password_hash=hash_password(password),
                    is_active=True,
                    must_change_password=True,
                )
                db.add(user)
                db.flush()
                row.user_id = user.id
                write_audit(
                    db,
                    action="STAFF_LOGIN_PROVISIONED_FROM_XLSX",
                    entity_type="hr_employee",
                    entity_id=str(row.id),
                    campus_id=campus.id,
                    details=f"{item['employee_id']} role={role_code} email={email} source=client_xlsx",
                )
                created.append(
                    NewCredential(
                        employee_id=item["employee_id"],
                        name=item["name"],
                        role=role_code,
                        login_username=email,
                        temporary_password=password,
                        must_change_password=True,
                    )
                )

        print("--- Import report ---")
        print(f"Created: {len(created)}")
        print(f"Replaced: {len(replaced)}")
        print(f"Skipped: {len(skipped)}")
        for line in skipped[:30]:
            print(f"  SKIP: {line}")
        if len(skipped) > 30:
            print(f"  ... {len(skipped) - 30} more")
        print("Role counts:", dict(role_counts))

        if args.dry_run:
            db.rollback()
            print("Dry-run complete. No DB writes.")
            return 0

        if skipped:
            # Soft warning only — still commit valid rows.
            print(f"WARNING: {len(skipped)} rows skipped; valid rows will still commit.")

        # Spot-check first created/replaced password without printing it.
        sample = (created or replaced)[0] if (created or replaced) else None
        if sample:
            user = db.scalar(select(User).where(User.email == sample.login_username.lower()))
            ok = bool(user and verify_password(sample.temporary_password, user.password_hash))
            print(f"Password verify sample {sample.employee_id}: {'OK' if ok else 'FAIL'}")
            if not ok:
                db.rollback()
                return 3

        if args.write_credentials:
            out = args.write_credentials
            out.parent.mkdir(parents=True, exist_ok=True)
            write_credential_handoff(
                out,
                created + replaced,
                note=(
                    f"Imported from client xlsx {args.xlsx.name} at "
                    f"{datetime.now(timezone.utc).isoformat()}. "
                    "Temporary passwords match the distributed Excel. Delete after use."
                ),
            )
            print(f"Credential handoff written: {out}")

        db.commit()
        print("Commit complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
