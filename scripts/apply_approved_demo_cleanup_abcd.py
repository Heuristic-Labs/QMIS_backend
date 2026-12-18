"""
Apply approved demo cleanup A–D against AWS RDS via tunnel.
Requires verified backup already taken. Does not touch the 6 remaining students
or @qmis.edu login Users.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url

ADM_IDS = [
    "09d84258-d8cc-415c-a6f3-9deb727a71ff",  # ADM-0023 ZZ Race
    "e31da668-7734-4f79-966d-8a61ee5fef39",  # ADM-0022 ZZ Clean
]
FO_IDS = [
    "66a1fa4c-ff19-495b-ac78-278fd89d1c26",  # student-gate-passes
    "6a466cb9-c557-46cc-b826-1cef0d61b6b3",  # student-re-enrollments
    "b0181c93-fd5b-4c12-a1fd-afc438d1dcfa",  # student-transfers
]
FINANCE_SNAPSHOT_ID = "66a13718-81dc-42fe-9aad-664784fbf19f"

DEMO_BODY_RE = re.compile(
    r"(DEMO-ADM-\d+|ADM-DEMO-\d+|DEMO-ENQ-\d+|Smoke Child[^\"]*|Flow Test Child|"
    r"Browser Child|Demo Child Sharma|Flow\d+ Kid|ZZ TEST Student|"
    r"ZZ Attendance|ZZ Marks|ZZ Documents|ZZ Transfer|ZZ Deny|"
    r"Persist Stu\w*|Verify Student\w*|LiveParent\d+ Child)",
    re.I,
)

HR_SEED_CODES = ("EMP-DIR-001", "EMP-COO-001", "EMP-PRI-001", "EMP-TCH-001")


def load_url() -> str:
    raw = ""
    path = Path(__file__).resolve().parents[1] / ".env.aws-tunnel"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("DATABASE_URL="):
            raw = line.split("=", 1)[1].strip()
            break
    url = make_url(raw)
    if url.host not in ("127.0.0.1", "localhost") or int(url.port or 0) != 15432:
        raise SystemExit("ABORT: tunnel only")
    return raw


def scrub_json(obj):
    """Remove or blank string leaves that match demo markers; drop list items that are demo-only."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out[k] = scrub_json(v)
        return out
    if isinstance(obj, list):
        kept = []
        for item in obj:
            if isinstance(item, (dict, list)):
                cleaned = scrub_json(item)
                blob = json.dumps(cleaned, default=str)
                if DEMO_BODY_RE.search(blob) and _looks_demo_record(cleaned):
                    continue
                kept.append(cleaned)
            elif isinstance(item, str) and DEMO_BODY_RE.search(item):
                continue
            else:
                kept.append(item)
        return kept
    if isinstance(obj, str) and DEMO_BODY_RE.search(obj):
        return DEMO_BODY_RE.sub("[removed-demo]", obj)
    return obj


def _looks_demo_record(item) -> bool:
    if not isinstance(item, dict):
        return False
    blob = " ".join(str(item.get(k) or "") for k in ("id", "name", "studentName", "admissionNumber", "receiptNo", "reference", "title"))
    return bool(DEMO_BODY_RE.search(blob) or DEMO_BODY_RE.search(json.dumps(item, default=str)[:400]))


def main() -> None:
    eng = create_engine(load_url(), pool_pre_ping=True)
    before = {}
    after = {}
    with eng.connect() as c:
        before["students"] = c.execute(text("SELECT count(*) FROM students")).scalar()
        before["admissions"] = c.execute(text("SELECT count(*) FROM admissions")).scalar()
        before["users_qmis"] = c.execute(
            text("SELECT count(*) FROM users WHERE lower(email) LIKE '%@qmis.edu'")
        ).scalar()
        before["hr_employees"] = c.execute(text("SELECT count(*) FROM hr_employees")).scalar()
        before["fo"] = c.execute(text("SELECT count(*) FROM front_office_records")).scalar()

    with eng.begin() as conn:
        # --- A: admissions ---
        for aid in ADM_IDS:
            row = conn.execute(
                text(
                    "SELECT admission_code, first_name, last_name FROM admissions WHERE id = CAST(:id AS uuid)"
                ),
                {"id": aid},
            ).mappings().first()
            print("A_target", aid, dict(row) if row else None)
            if not row:
                continue
            conn.execute(
                text("DELETE FROM admission_referrals WHERE admission_id = CAST(:id AS uuid)"),
                {"id": aid},
            )
            try:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "UPDATE admission_enquiries SET converted_admission_id = NULL "
                            "WHERE converted_admission_id = CAST(:id AS uuid)"
                        ),
                        {"id": aid},
                    )
            except Exception as exc:  # noqa: BLE001
                print("A_enq_link_skip", type(exc).__name__)
            n = conn.execute(
                text("DELETE FROM admissions WHERE id = CAST(:id AS uuid)"), {"id": aid}
            ).rowcount
            print("A_deleted", aid, n)

        # --- C: front office ---
        for fid in FO_IDS:
            row = conn.execute(
                text(
                    "SELECT collection FROM front_office_records WHERE id = CAST(:id AS uuid)"
                ),
                {"id": fid},
            ).mappings().first()
            print("C_target", fid, dict(row) if row else None)
            n = conn.execute(
                text("DELETE FROM front_office_records WHERE id = CAST(:id AS uuid)"),
                {"id": fid},
            ).rowcount
            print("C_deleted", fid, n)

        # --- B: finance snapshot scrub ---
        snap = conn.execute(
            text(
                "SELECT body FROM finance_records WHERE id = CAST(:id AS uuid) AND collection = 'snapshot'"
            ),
            {"id": FINANCE_SNAPSHOT_ID},
        ).scalar()
        if snap is None:
            print("B_snapshot missing")
        else:
            body = snap if isinstance(snap, dict) else json.loads(snap)
            before_blob = json.dumps(body, default=str)
            cleaned = scrub_json(body)
            after_blob = json.dumps(cleaned, default=str)
            still = bool(DEMO_BODY_RE.search(after_blob))
            conn.execute(
                text(
                    "UPDATE finance_records SET body = CAST(:body AS jsonb) "
                    "WHERE id = CAST(:id AS uuid) AND collection = 'snapshot'"
                ),
                {"id": FINANCE_SNAPSHOT_ID, "body": after_blob},
            )
            print(
                "B_scrubbed",
                "before_len",
                len(before_blob),
                "after_len",
                len(after_blob),
                "demo_markers_remain",
                still,
            )

        # --- D: HR seed profiles (not Users) ---
        # Only delete if: email @qmis.edu OR known EMP-*-001 codes, and no other tables block.
        code_list = ", ".join(f"'{c}'" for c in HR_SEED_CODES)
        candidates = conn.execute(
            text(
                f"""
                SELECT id::text, employee_code, email, user_id::text
                FROM hr_employees
                WHERE lower(email) LIKE '%@qmis.edu'
                   OR employee_code IN ({code_list})
                ORDER BY employee_code
                """
            )
        ).mappings().all()
        print("D_candidates", len(candidates))
        for row in candidates:
            hid = row["id"]
            try:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            "DELETE FROM document_items WHERE record_id IN "
                            "(SELECT id FROM document_records WHERE employee_id = CAST(:id AS uuid))"
                        ),
                        {"id": hid},
                    )
                    conn.execute(
                        text(
                            "DELETE FROM document_records WHERE employee_id = CAST(:id AS uuid)"
                        ),
                        {"id": hid},
                    )
                    n = conn.execute(
                        text("DELETE FROM hr_employees WHERE id = CAST(:id AS uuid)"),
                        {"id": hid},
                    ).rowcount
                    print("D_deleted", row["employee_code"], row["email"], n)
            except Exception as exc:  # noqa: BLE001
                print("D_skip", row["employee_code"], type(exc).__name__, str(exc)[:200])

        # Integrity checks inside same transaction context before commit
        students = conn.execute(
            text("SELECT admission_number, full_name FROM students ORDER BY 1")
        ).all()
        print("students_remain", students)
        qmis = conn.execute(
            text("SELECT count(*) FROM users WHERE lower(email) LIKE '%@qmis.edu'")
        ).scalar()
        print("qmis_edu_users", qmis)
        if int(qmis or 0) < 41:
            raise RuntimeError("ABORT: @qmis.edu user count dropped below 41")
        if len(students) != 6:
            raise RuntimeError(f"ABORT: expected 6 students, got {len(students)}")

    with eng.connect() as c:
        after["students"] = c.execute(text("SELECT count(*) FROM students")).scalar()
        after["admissions"] = c.execute(text("SELECT count(*) FROM admissions")).scalar()
        after["users_qmis"] = c.execute(
            text("SELECT count(*) FROM users WHERE lower(email) LIKE '%@qmis.edu'")
        ).scalar()
        after["hr_employees"] = c.execute(text("SELECT count(*) FROM hr_employees")).scalar()
        after["fo"] = c.execute(text("SELECT count(*) FROM front_office_records")).scalar()
        # residual soft flags
        zz = c.execute(
            text(
                "SELECT admission_code, first_name, last_name FROM admissions "
                "WHERE first_name ILIKE 'ZZ%' OR admission_code ILIKE '%DEMO%'"
            )
        ).all()
        fo_hits = c.execute(
            text(
                "SELECT count(*) FROM front_office_records WHERE body::text ~* "
                "'(DEMO-ADM|ADM-DEMO|Smoke Child|Flow Test|Browser Child|Demo Child|ZZ Attendance)'"
            )
        ).scalar()
        fin_hits = c.execute(
            text(
                "SELECT count(*) FROM finance_records WHERE collection='snapshot' AND body::text ~* "
                "'(DEMO-ADM|ADM-DEMO|Smoke Child|Flow Test|Browser Child|Demo Child Sharma)'"
            )
        ).scalar()
        print("AFTER", after)
        print("BEFORE", before)
        print("residual_zz_admissions", zz)
        print("residual_fo_hits", fo_hits)
        print("residual_finance_demo_hits", fin_hits)


if __name__ == "__main__":
    main()
