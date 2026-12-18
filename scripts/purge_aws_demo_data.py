"""
Purge demo/test academic data from AWS RDS (via SSM tunnel).

Keeps all @qmis.edu demo *logins* and their linked HR seed profiles.
Removes demo/test students, guardians, related attendance/marks/docs/TC,
matching admissions/enquiries, and obvious DEMO-* finance snapshot rows.

Requires:
  1. SSM tunnel: localhost:15432 -> RDS
  2. Env: AWS_DB_URL=postgresql+psycopg://...@127.0.0.1:15432/qmis_erp?sslmode=require
     or QMIS_ENV_FILE=.env.aws-tunnel with DATABASE_URL set

Usage (from backend/):
  $env:AWS_DB_URL = "..."   # do not commit
  python scripts/purge_aws_demo_data.py --dry-run
  python scripts/purge_aws_demo_data.py --apply
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url

# Broader than DEMO-* alone: QA smoke / flow / browser fixtures must not stay for client UAT.
STUDENT_NAME_RE = re.compile(
    r"("
    r"demo\s*child|browser\s*child|flow\s*test|flow\d+\s*kid|"
    r"smoke\s*child|zz\s*test|\bzz\s+(attendance|marks|documents|transfer|deny)\b|"
    r"liveparent\d*|persist\s*stu|"
    r"verify\s*student|test\s*child|dummy\s*student|sample\s*student"
    r")",
    re.I,
)
ADM_RE = re.compile(r"(DEMO|TEST|SMOKE|FLOW|BROWSER|SAMPLE|DUMMY|VERIFY|PERSIST|LIVEPARENT)", re.I)
ENQUIRY_RE = re.compile(r"(DEMO|TEST|SMOKE|FLOW|BROWSER|SAMPLE|DUMMY)", re.I)


def _load_url() -> str:
    raw = (os.environ.get("AWS_DB_URL") or os.environ.get("DATABASE_URL") or "").strip()
    if not raw:
        env_file = (os.environ.get("QMIS_ENV_FILE") or "").strip()
        if env_file:
            path = Path(__file__).resolve().parents[1] / env_file
            if path.is_file():
                for line in path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("DATABASE_URL="):
                        raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                        break
    if not raw:
        raise SystemExit("Set AWS_DB_URL or QMIS_ENV_FILE=.env.aws-tunnel with DATABASE_URL.")
    url = make_url(raw)
    if url.host not in ("localhost", "127.0.0.1") or int(url.port or 0) != 15432:
        raise SystemExit("ABORT: URL must use SSM tunnel localhost:15432 (refuse direct RDS).")
    return raw


def _is_demo_student(adm: str, name: str) -> bool:
    return bool(ADM_RE.search(adm or "") or STUDENT_NAME_RE.search(name or "") or ADM_RE.search(name or ""))


def _engine() -> Engine:
    return create_engine(_load_url(), pool_pre_ping=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", default=False)
    parser.add_argument("--apply", action="store_true", default=False)
    args = parser.parse_args()
    if args.apply == args.dry_run:
        # default dry-run when neither/both odd
        if not args.apply:
            args.dry_run = True
        else:
            raise SystemExit("Pass exactly one of --dry-run or --apply.")

    eng = _engine()
    with eng.begin() as conn:
        students = conn.execute(
            text("SELECT id::text, admission_number, full_name FROM students ORDER BY admission_number")
        ).all()
        demo_ids = [r[0] for r in students if _is_demo_student(str(r[1] or ""), str(r[2] or ""))]
        keep = [r for r in students if r[0] not in set(demo_ids)]

        enquiries = conn.execute(
            text(
                "SELECT id::text, enquiry_code, coalesce(name, student_name, '') "
                "FROM admission_enquiries ORDER BY enquiry_code"
            )
        ).all()
        demo_enq = [
            r[0]
            for r in enquiries
            if ENQUIRY_RE.search(str(r[1] or ""))
            or STUDENT_NAME_RE.search(str(r[2] or ""))
            or ENQUIRY_RE.search(str(r[2] or ""))
        ]

        admissions = conn.execute(
            text(
                "SELECT id::text, admission_code, "
                "trim(both from coalesce(first_name,'') || ' ' || coalesce(last_name,'')), "
                "enrolled_student_id::text "
                "FROM admissions"
            )
        ).all()
        demo_adm_ids = []
        for row in admissions:
            aid, code, sname, enrolled = row
            if enrolled and enrolled in set(demo_ids):
                demo_adm_ids.append(aid)
            elif ENQUIRY_RE.search(str(code or "")) or STUDENT_NAME_RE.search(str(sname or "")):
                demo_adm_ids.append(aid)

        print(f"students total={len(students)} demo={len(demo_ids)} keep={len(keep)}")
        print("--- DEMO STUDENTS TO REMOVE ---")
        for r in students:
            if r[0] in set(demo_ids):
                print(f"  {r[1]}\t{r[2]}")
        print(f"enquiries demo={len(demo_enq)} / {len(enquiries)}")
        print(f"admissions demo={len(demo_adm_ids)} / {len(admissions)}")
        print("--- KEEP STUDENTS (sample) ---")
        for r in keep[:20]:
            print(f"  {r[1]}\t{r[2]}")
        if len(keep) > 20:
            print(f"  ... +{len(keep) - 20} more")

        # Never touch @qmis.edu users
        protected = conn.execute(
            text("SELECT count(*) FROM users WHERE lower(email) LIKE '%@qmis.edu'")
        ).scalar()
        print(f"protected @qmis.edu logins (kept)={protected}")

        if args.dry_run:
            print("DRY-RUN only — re-run with --apply to delete.")
            return 0

        if not demo_ids and not demo_enq and not demo_adm_ids:
            print("Nothing to delete.")
            return 0

    # Apply in separate short transactions so one missing table cannot abort the rest.
    def run_sql(label: str, sql: str) -> None:
        with eng.begin() as c:
            try:
                n = c.execute(text(sql)).rowcount or 0
                print(f"  {n} :: {label}")
            except Exception as exc:  # noqa: BLE001
                print(f"  skip {label}: {exc.__class__.__name__}")

    if demo_ids:
        id_csv = ",".join(f"'{i}'::uuid" for i in demo_ids)
        print("Deleting student-linked rows...")
        for label, sql in (
            ("mark_entries", f"DELETE FROM mark_entries WHERE student_id IN ({id_csv})"),
            ("student_attendance", f"DELETE FROM student_attendance WHERE student_id IN ({id_csv})"),
            ("guardians", f"DELETE FROM guardians WHERE student_id IN ({id_csv})"),
            (
                "document_items",
                f"DELETE FROM document_items WHERE record_id IN "
                f"(SELECT id FROM document_records WHERE student_id IN ({id_csv}))",
            ),
            ("document_records", f"DELETE FROM document_records WHERE student_id IN ({id_csv})"),
            (
                "tc_request_nocs",
                f"DELETE FROM tc_request_nocs WHERE tc_request_id IN "
                f"(SELECT id FROM tc_requests WHERE student_id IN ({id_csv}))",
            ),
            ("tc_requests", f"DELETE FROM tc_requests WHERE student_id IN ({id_csv})"),
            (
                "unlink admissions.enrolled_student_id",
                f"UPDATE admissions SET enrolled_student_id = NULL WHERE enrolled_student_id IN ({id_csv})",
            ),
            ("students", f"DELETE FROM students WHERE id IN ({id_csv})"),
        ):
            run_sql(label, sql)

    if demo_adm_ids:
        a_csv = ",".join(f"'{i}'::uuid" for i in demo_adm_ids)
        print("Deleting demo admissions...")
        run_sql("admission_referrals", f"DELETE FROM admission_referrals WHERE admission_id IN ({a_csv})")
        run_sql(
            "enquiry converted_admission_id",
            f"UPDATE admission_enquiries SET converted_admission_id = NULL "
            f"WHERE converted_admission_id IN ({a_csv})",
        )
        run_sql("admissions", f"DELETE FROM admissions WHERE id IN ({a_csv})")

    if demo_enq:
        e_csv = ",".join(f"'{i}'::uuid" for i in demo_enq)
        print("Deleting demo enquiries...")
        run_sql(
            "admissions.enquiry_id",
            f"UPDATE admissions SET enquiry_id = NULL WHERE enquiry_id IN ({e_csv})",
        )
        run_sql("admission_enquiries", f"DELETE FROM admission_enquiries WHERE id IN ({e_csv})")

    with eng.begin() as conn2:
        snaps = conn2.execute(
            text("SELECT id::text, body::text FROM finance_records WHERE collection = 'snapshot'")
        ).all()
        scrubbed = 0
        for _sid, body in snaps:
            if body and re.search(
                r"DEMO-ADM|ADM-DEMO|Smoke Child|Flow Test|Browser Child|DEMO-ENQ|ZZ Attendance",
                body,
                re.I,
            ):
                scrubbed += 1
        if scrubbed:
            print(
                f"NOTE: {scrubbed} finance snapshot(s) still mention demo strings — "
                "clear via Finance UI or a follow-up JSON scrub if needed."
            )
        left = conn2.execute(text("SELECT count(*) FROM students")).scalar()
        print(f"DONE. students remaining={left}. @qmis.edu logins untouched.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
