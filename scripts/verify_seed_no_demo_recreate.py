"""Isolated restart test: seed must not recreate demo business records.

Uses an in-memory SQLite DB (disposable). Never touches AWS.
"""
from __future__ import annotations

import os
import sys

os.environ["DATABASE_URL"] = "sqlite+pysqlite:///:memory:"
os.environ["ENVIRONMENT"] = "development"
os.environ["OTP_DEBUG"] = "true"
os.environ.setdefault("JWT_SECRET", "test-secret-phase-e-seed-restart")

from sqlalchemy import func, select

from app.core.database import SessionLocal, engine
from app.models import Base, CalendarEvent, HrEmployee, Student
from app.services.seed import seed_reference_data


def main() -> int:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_reference_data(db)
        students_1 = db.scalar(select(func.count()).select_from(Student)) or 0
        demo_stu = db.scalar(
            select(func.count()).select_from(Student).where(Student.admission_number == "ADM-DEMO-001")
        ) or 0
        hr_dir = db.scalar(
            select(func.count()).select_from(HrEmployee).where(HrEmployee.employee_code == "EMP-DIR-001")
        ) or 0
        cal_demo = db.scalar(
            select(func.count()).select_from(CalendarEvent).where(CalendarEvent.code.like("CAL-DEMO%"))
        ) or 0
        # Second startup (restart)
        seed_reference_data(db)
        students_2 = db.scalar(select(func.count()).select_from(Student)) or 0
        demo_stu_2 = db.scalar(
            select(func.count()).select_from(Student).where(Student.admission_number == "ADM-DEMO-001")
        ) or 0
        hr_dir_2 = db.scalar(
            select(func.count()).select_from(HrEmployee).where(HrEmployee.employee_code == "EMP-DIR-001")
        ) or 0
        cal_demo_2 = db.scalar(
            select(func.count()).select_from(CalendarEvent).where(CalendarEvent.code.like("CAL-DEMO%"))
        ) or 0

    report = {
        "students_after_first_seed": students_1,
        "students_after_second_seed": students_2,
        "ADM-DEMO-001": demo_stu_2,
        "EMP-DIR-001": hr_dir_2,
        "CAL-DEMO": cal_demo_2,
        "ok": demo_stu_2 == 0 and hr_dir_2 == 0 and cal_demo_2 == 0,
    }
    print(report)
    if not report["ok"]:
        raise SystemExit("FAIL: seed recreated demo business records")
    print("SEED_RESTART_OK=1")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
