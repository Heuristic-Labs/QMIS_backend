"""
READ-ONLY audit of AWS RDS (via SSM tunnel localhost:15432).

Classifies counts and candidate demo/test rows. Never deletes.
Uses QMIS_ENV_FILE=.env.aws-tunnel or AWS_DB_URL.

Output: JSON summary printed to stdout + optional --out path.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url

SOFT_DEMO_RE = re.compile(
    r"(demo|dummy|synthetic|sample|test|smoke|browser|flow\d*|persist\s*stu|"
    r"liveparent|verify\s*student|\bzz\b|mock|fixture|qmis\.edu)",
    re.I,
)


def load_url() -> str:
    raw = ( __import__("os").environ.get("AWS_DB_URL")
        or __import__("os").environ.get("DATABASE_URL")
        or ""
    ).strip()
    if not raw:
        env_file = (__import__("os").environ.get("QMIS_ENV_FILE") or "").strip()
        if env_file:
            path = Path(__file__).resolve().parents[1] / env_file
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith("DATABASE_URL="):
                    raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                    break
    if not raw:
        raise SystemExit("Set AWS_DB_URL or QMIS_ENV_FILE")
    url = make_url(raw)
    if url.host not in ("localhost", "127.0.0.1") or int(url.port or 0) != 15432:
        raise SystemExit("ABORT: must use tunnel localhost:15432")
    return raw


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    eng = create_engine(load_url(), pool_pre_ping=True)
    report: dict = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "mode": "read_only",
        "tables": {},
        "students": {"all": [], "classification": {}},
        "users": {"qmisEduDemoLogins": [], "otherSample": []},
        "hr": {"demoLinkedProfiles": [], "counts": {}},
        "jsonCollections": {},
        "financeSnapshotFlags": [],
        "calendar": [],
        "proposedFurtherDeletions": [],
        "mustPreserveUntilClientConfirms": [],
        "systemPreserve": [],
        "notes": [],
    }

    with eng.connect() as conn:
        tables = conn.execute(
            text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1"
            )
        ).scalars().all()
        for t in tables:
            try:
                n = conn.execute(text(f'SELECT count(*) FROM "{t}"')).scalar()
                report["tables"][t] = int(n or 0)
            except Exception as exc:  # noqa: BLE001
                report["tables"][t] = f"error:{type(exc).__name__}"

        # Students — all remaining are UNVERIFIED (client confirm)
        rows = conn.execute(
            text(
                "SELECT id::text, admission_number, full_name, class_name, section, "
                "placement_status, parent_user_id::text, student_user_id::text "
                "FROM students ORDER BY admission_number"
            )
        ).mappings().all()
        for r in rows:
            item = dict(r)
            report["students"]["all"].append(item)
            report["mustPreserveUntilClientConfirms"].append(
                {
                    "entity": "student",
                    "id": item["id"],
                    "admissionNumber": item["admission_number"],
                    "name": item["full_name"],
                    "reason": "Remaining after prior purge; client must classify genuine vs test",
                }
            )

        # Users
        users = conn.execute(
            text(
                "SELECT u.id::text, u.email, r.code AS role, u.is_active, u.must_change_password "
                "FROM users u LEFT JOIN roles r ON r.id = u.role_id ORDER BY u.email"
            )
        ).mappings().all()
        for u in users:
            email = (u["email"] or "").lower()
            if email.endswith("@qmis.edu"):
                report["users"]["qmisEduDemoLogins"].append(dict(u))
            elif SOFT_DEMO_RE.search(email):
                report["users"]["otherSample"].append(dict(u))

        # HR demo-linked seed profiles (EMP-DIR-001 etc.)
        hr = conn.execute(
            text(
                "SELECT id::text, employee_code, first_name, last_name, email, role_title, status "
                "FROM hr_employees ORDER BY employee_code"
            )
        ).mappings().all()
        report["hr"]["counts"] = {"total": len(hr)}
        for row in hr:
            code = str(row["employee_code"] or "")
            email = str(row["email"] or "").lower()
            if email.endswith("@qmis.edu") or re.search(
                r"EMP-(DIR|COO|PRI|TCH)-001", code, re.I
            ):
                report["hr"]["demoLinkedProfiles"].append(dict(row))

        # JSON bag tables
        for table, key_col in (
            ("ops_records", "collection"),
            ("finance_records", "collection"),
            ("academics_records", "collection"),
            ("hr_records", "collection"),
            ("front_office_records", "collection"),
            ("audit_records", "collection"),
        ):
            if table not in report["tables"] or not isinstance(report["tables"][table], int):
                continue
            cols = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=:t"
                ),
                {"t": table},
            ).scalars().all()
            if key_col not in cols:
                continue
            groups = conn.execute(
                text(
                    f'SELECT "{key_col}" AS collection, count(*) AS n '
                    f'FROM "{table}" GROUP BY 1 ORDER BY 1'
                )
            ).mappings().all()
            report["jsonCollections"][table] = [dict(g) for g in groups]

            # Flag bodies containing soft demo markers (sample only, first hits)
            if "body" in cols:
                hits = conn.execute(
                    text(
                        f"""
                        SELECT id::text AS id, "{key_col}" AS collection
                        FROM "{table}"
                        WHERE body::text ~* '(DEMO-ADM|ADM-DEMO|DEMO-ENQ|Smoke Child|Flow Test|Browser Child|Demo Child|ZZ Attendance|MOCK_|fixture)'
                        LIMIT 50
                        """
                    )
                ).mappings().all()
                if hits:
                    if table == "finance_records":
                        report["financeSnapshotFlags"] = [dict(h) for h in hits]
                    else:
                        report["jsonCollections"][f"{table}__demoBodyHits"] = [dict(h) for h in hits]

        # Calendar
        if "calendar_events" in report["tables"]:
            cal = conn.execute(
                text(
                    "SELECT id::text, title, event_type, start_date::text, description "
                    "FROM calendar_events ORDER BY start_date NULLS LAST LIMIT 200"
                )
            ).mappings().all()
            report["calendar"] = [dict(c) for c in cal]

        # Admissions / enquiries residual soft flags (not auto-delete)
        for label, sql in (
            (
                "enquiries_soft_flag",
                "SELECT id::text, enquiry_code, name FROM admission_enquiries "
                "WHERE enquiry_code ~* 'DEMO|TEST|SMOKE|FLOW|BROWSER' "
                "OR name ~* 'demo|smoke|flow|browser|test child' LIMIT 50",
            ),
            (
                "admissions_soft_flag",
                "SELECT id::text, admission_code, first_name, last_name FROM admissions "
                "WHERE admission_code ~* 'DEMO|TEST' "
                "OR first_name ~* 'demo|smoke|flow|browser|zz' LIMIT 50",
            ),
        ):
            try:
                report[label] = [dict(r) for r in conn.execute(text(sql)).mappings().all()]
            except Exception as exc:  # noqa: BLE001
                report[label] = [{"error": type(exc).__name__}]

        # Proposed further deletions: ONLY previously confirmed patterns already purged;
        # remaining soft flags go to client confirmation — no auto list for the 6 students.
        report["proposedFurtherDeletions"] = [
            {
                "action": "scrub_finance_snapshot_demo_strings",
                "status": "proposed",
                "risk": "medium",
                "note": "JSON body may still reference purged DEMO-/Smoke/Flow students",
                "requiresApproval": True,
            },
            {
                "action": "optional_remove_hr_demo_seed_profiles",
                "status": "proposed_optional",
                "risk": "low",
                "targets": "EMP-DIR-001 / EMP-COO-001 / EMP-PRI-001 / EMP-TCH-001 and other @qmis.edu HR rows",
                "note": "Keep users; HR profile rows are for demo login UX only",
                "requiresApproval": True,
            },
            {
                "action": "classify_remaining_6_students",
                "status": "blocked_pending_client",
                "targets": [s["admission_number"] for s in report["students"]["all"]],
                "requiresApproval": True,
            },
        ]

        report["systemPreserve"] = [
            "campuses",
            "roles",
            "permissions",
            "role_permissions",
            "academic_years",
            "financial_years",
            "users (@qmis.edu + genuine staff)",
            "alembic_version",
        ]
        report["notes"] = [
            "Prior purge already removed 25 demo/test students + linked admissions/enquiries.",
            "ENVIRONMENT=development on ECS still enables seed_demo_accounts (logins repair).",
            "Local seed.py fixed to not create ADM-DEMO-001; ECS image not yet redeployed.",
            "ESSL_ADMS_ENABLED must remain false.",
            "No further production deletes without explicit approval after this report.",
        ]

    text_out = json.dumps(report, indent=2, default=str)
    print(text_out)
    if args.out:
        Path(args.out).write_text(text_out, encoding="utf-8")
        print(f"Wrote {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
