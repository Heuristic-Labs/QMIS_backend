"""Spot-check client xlsx passwords against local sqlite (no password prints)."""

from __future__ import annotations

from pathlib import Path

import openpyxl
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker

from app.core.security import verify_password
from app.models import HrEmployee, Role, User

BACKEND = Path(__file__).resolve().parents[1]
XLSX = BACKEND.parent / "Queen_Mira_Staff_Login_Credentials_CLIENT (2) (2).xlsx"


def main() -> int:
    wb = openpyxl.load_workbook(XLSX, data_only=True)
    ws = wb.active
    headers = [str(c.value or "").strip() for c in next(ws.iter_rows(min_row=1, max_row=1))]
    col = {h: i for i, h in enumerate(headers)}
    samples: list[tuple[str, str, str, str]] = []
    all_rows: list[tuple[str, str, str, str]] = []
    for raw in ws.iter_rows(min_row=2, values_only=True):
        emp = str(raw[col["Employee ID"]] or "").strip()
        if not emp.startswith("EMP-QMIS-"):
            continue
        row = (
            emp,
            str(raw[col["Login Email"]] or "").strip().lower(),
            str(raw[col["Temporary Password"]] or "").strip(),
            str(raw[col["Role"]] or "").strip().lower().replace(" ", "").replace("_", ""),
        )
        all_rows.append(row)
        if len(samples) < 5:
            samples.append(row)
    if all_rows:
        samples.append(all_rows[-1])

    engine = create_engine("sqlite+pysqlite:///./qmis_erp_local.db")
    Session = sessionmaker(bind=engine)
    ok_n = fail_n = missing = 0
    with Session() as db:
        emp_n = db.scalar(
            select(func.count())
            .select_from(HrEmployee)
            .where(HrEmployee.employee_code.like("EMP-QMIS-%"))
        )
        linked = db.scalar(
            select(func.count())
            .select_from(HrEmployee)
            .where(
                HrEmployee.employee_code.like("EMP-QMIS-%"),
                HrEmployee.user_id.is_not(None),
            )
        )
        print(f"emp_qmis={emp_n} linked_users={linked}")

        for emp, email, pw, role in samples:
            user = db.scalar(select(User).where(User.email == email))
            if not user:
                print(f"{emp} MISSING {email}")
                missing += 1
                continue
            ok = verify_password(pw, user.password_hash)
            rcode = db.get(Role, user.role_id).code if user.role_id else None
            print(
                f"{emp} {'OK' if ok else 'BAD_PW'} must_change={user.must_change_password} "
                f"active={user.is_active} role={rcode} expected={role}"
            )
            ok_n += int(ok)
            fail_n += int(not ok)

        # Full pass without printing passwords
        for emp, email, pw, role in all_rows:
            user = db.scalar(select(User).where(User.email == email))
            if not user or not verify_password(pw, user.password_hash):
                fail_n += 1
                print(f"FULL_CHECK_FAIL {emp}")
            else:
                ok_n += 1
        print(f"full_check ok={ok_n} fail_or_missing_lines={fail_n + missing}")
    return 0 if fail_n == 0 and missing == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
