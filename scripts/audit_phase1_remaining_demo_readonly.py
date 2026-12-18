"""
READ-ONLY Phase-1 residual demo audit (AWS via SSM tunnel localhost:15432).

Finds confirmed DEMO-EVE / CAL-DEMO / AN-DEMO / [DEMO] / DEMO-* patterns across
calendar, announcements, tasks, escalations, JSON bags, and related tables.
Never deletes. Stop for human approval before any production DELETE.

Usage:
  set QMIS_ENV_FILE=.env.aws-tunnel
  python scripts/audit_phase1_remaining_demo_readonly.py --out ../../local/credentials/aws-phase1-remaining-demo.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url


def load_url() -> str:
    raw = (os.environ.get("AWS_DB_URL") or os.environ.get("DATABASE_URL") or "").strip()
    if not raw:
        env_file = (os.environ.get("QMIS_ENV_FILE") or "").strip()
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


def _rows(conn, sql: str, **params):
    return [dict(r) for r in conn.execute(text(sql), params).mappings().all()]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    eng = create_engine(load_url(), pool_pre_ping=True)
    report: dict = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "mode": "read_only_phase1_remaining",
        "confirmedDemoCandidates": {},
        "unverifiedKeep": {},
        "proposedDeletionList": [],
        "preserve": [
            "users (all login accounts)",
            "students (6 remaining — client classify)",
            "roles / permissions / role_permissions",
            "audit_logs",
            "campuses / academic_years / financial_years",
            "alembic_version",
        ],
        "notes": [
            "No production deletes in this script.",
            "Calendar rows with code CAL-DEMO* or description DEMO-EVE / title Demo* are confirmed synthetic from demo_seed_evening.py.",
            "Announcements AN-DEMO*, tasks/escalations titled [DEMO], FO public_id DEMO-FO*, HR DEMO-HR* are confirmed synthetic.",
            "Genuine-looking calendar holidays (Diwali, Christmas, etc.) are NOT auto-listed for delete.",
            "Stop for approval before applying proposedDeletionList.",
        ],
    }

    with eng.connect() as conn:
        # --- Calendar: confirmed DEMO-EVE / CAL-DEMO ---
        cal = _rows(
            conn,
            """
            SELECT id::text, code, title, event_type, start_date::text, end_date::text, description
            FROM calendar_events
            WHERE code ~* '^CAL-DEMO'
               OR coalesce(description,'') ~* 'DEMO-EVE'
               OR title ~* '^(Demo |\\[DEMO\\])'
            ORDER BY start_date NULLS LAST
            """,
        )
        report["confirmedDemoCandidates"]["calendar_events"] = cal
        for row in cal:
            report["proposedDeletionList"].append(
                {
                    "table": "calendar_events",
                    "id": row["id"],
                    "code": row.get("code"),
                    "title": row.get("title"),
                    "reason": "Confirmed demo_seed_evening / DEMO-EVE calendar",
                    "risk": "low",
                    "dependencies": "none expected (standalone calendar_events)",
                    "requiresApproval": True,
                }
            )

        # Other calendar (preserve unless client says otherwise)
        other_cal = _rows(
            conn,
            """
            SELECT id::text, code, title, event_type, start_date::text
            FROM calendar_events
            WHERE NOT (
                code ~* '^CAL-DEMO'
                OR coalesce(description,'') ~* 'DEMO-EVE'
                OR title ~* '^(Demo |\\[DEMO\\])'
            )
            ORDER BY start_date NULLS LAST
            """,
        )
        report["unverifiedKeep"]["calendar_events_other"] = other_cal

        # --- Announcements ---
        anns = _rows(
            conn,
            """
            SELECT id::text, code, title, left(coalesce(message,''), 120) AS message_preview
            FROM announcements
            WHERE code ~* '^AN-DEMO' OR title ~* 'demo' OR coalesce(message,'') ~* 'evening management demo'
            ORDER BY code
            """,
        )
        report["confirmedDemoCandidates"]["announcements"] = anns
        for row in anns:
            report["proposedDeletionList"].append(
                {
                    "table": "announcements",
                    "id": row["id"],
                    "code": row.get("code"),
                    "title": row.get("title"),
                    "reason": "Confirmed AN-DEMO / evening demo notice",
                    "risk": "low",
                    "dependencies": "announcement_replies / announcement_responses (cascade or delete children first)",
                    "requiresApproval": True,
                }
            )

        # --- Tasks ---
        tasks = _rows(
            conn,
            """
            SELECT id::text, task_no, title, status
            FROM tasks
            WHERE title ~* '^\\[DEMO\\]' OR title ~* 'DEMO-EVE'
            ORDER BY task_no
            """,
        )
        report["confirmedDemoCandidates"]["tasks"] = tasks
        for row in tasks:
            report["proposedDeletionList"].append(
                {
                    "table": "tasks",
                    "id": row["id"],
                    "title": row.get("title"),
                    "reason": "Confirmed [DEMO] task from demo_seed_evening",
                    "risk": "low",
                    "dependencies": "task_events (delete children first)",
                    "requiresApproval": True,
                }
            )

        # --- Escalations (no title column on AWS schema) ---
        esc = _rows(
            conn,
            """
            SELECT id::text, esc_no, left(coalesce(description,''), 120) AS description_preview,
                   left(coalesce(full_description,''), 120) AS full_preview, status
            FROM escalations
            WHERE coalesce(description,'') ~* '^\\[DEMO\\]'
               OR coalesce(full_description,'') ~* '^\\[DEMO\\]|DEMO-EVE'
               OR coalesce(description,'') ~* 'DEMO-EVE'
            ORDER BY esc_no
            """,
        )
        report["confirmedDemoCandidates"]["escalations"] = esc
        for row in esc:
            report["proposedDeletionList"].append(
                {
                    "table": "escalations",
                    "id": row["id"],
                    "esc_no": row.get("esc_no"),
                    "description": row.get("description_preview"),
                    "reason": "Confirmed [DEMO] escalation",
                    "risk": "low",
                    "dependencies": "none critical",
                    "requiresApproval": True,
                }
            )

        # --- TC requests ---
        tc_cols = {
            r
            for r in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name='tc_requests'"
                )
            ).scalars().all()
        }
        code_col = "code" if "code" in tc_cols else ("request_code" if "request_code" in tc_cols else None)
        if code_col:
            tc = _rows(
                conn,
                f"""
                SELECT id::text, {code_col} AS code, status
                FROM tc_requests
                WHERE {code_col} ~* '^TC-DEMO'
                """,
            )
        else:
            tc = []
        report["confirmedDemoCandidates"]["tc_requests"] = tc
        for row in tc:
            report["proposedDeletionList"].append(
                {
                    "table": "tc_requests",
                    "id": row["id"],
                    "code": row.get("code"),
                    "reason": "Confirmed TC-DEMO",
                    "risk": "low",
                    "dependencies": "tc_request_nocs",
                    "requiresApproval": True,
                }
            )

        # --- Students still with DEMO-ADM (should be none after purge) ---
        demo_stu = _rows(
            conn,
            """
            SELECT id::text, admission_number, full_name
            FROM students
            WHERE admission_number ~* '^DEMO-ADM' OR full_name ~* 'Demo Child'
            """,
        )
        report["confirmedDemoCandidates"]["students_demo_adm"] = demo_stu

        # --- FO DEMO-FO* ---
        fo = _rows(
            conn,
            """
            SELECT id::text, collection, public_id
            FROM front_office_records
            WHERE public_id ~* '^DEMO-FO'
               OR body::text ~* '(DEMO-ADM|DEMO-FO|Demo School|DEMO-EVE)'
            """,
        )
        report["confirmedDemoCandidates"]["front_office_records"] = fo
        for row in fo:
            report["proposedDeletionList"].append(
                {
                    "table": "front_office_records",
                    "id": row["id"],
                    "collection": row.get("collection"),
                    "public_id": row.get("public_id"),
                    "reason": "Confirmed DEMO-FO / demo body",
                    "risk": "low",
                    "requiresApproval": True,
                }
            )

        # --- HR records DEMO-HR* ---
        hr_rec = _rows(
            conn,
            """
            SELECT id::text, collection, public_id
            FROM hr_records
            WHERE public_id ~* '^DEMO-HR'
               OR body::text ~* '(DEMO-HR|DEMO-EVE|Demo Child|EMP-DIR-001|EMP-TCH-001)'
            LIMIT 100
            """,
        )
        report["confirmedDemoCandidates"]["hr_records"] = hr_rec
        for row in hr_rec:
            report["proposedDeletionList"].append(
                {
                    "table": "hr_records",
                    "id": row["id"],
                    "collection": row.get("collection"),
                    "public_id": row.get("public_id"),
                    "reason": "Confirmed DEMO-HR / demo marker in body",
                    "risk": "medium",
                    "requiresApproval": True,
                }
            )

        # --- Soft scan JSON bags (sample hits) ---
        for table in (
            "ops_records",
            "finance_records",
            "academics_records",
            "audit_records",
            "hr_records",
            "front_office_records",
        ):
            bag_cols = {
                r
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name=:t"
                    ),
                    {"t": table},
                ).scalars().all()
            }
            if "body" not in bag_cols or "collection" not in bag_cols:
                continue
            pid_select = "public_id" if "public_id" in bag_cols else "NULL::text AS public_id"
            soft = _rows(
                conn,
                f"""
                SELECT id::text AS id, collection, {pid_select}
                FROM {table}
                WHERE body::text ~* '(DEMO-EVE|DEMO-ADM|ADM-DEMO|CAL-DEMO|AN-DEMO|\\[DEMO\\]|DEMO-FO|DEMO-HR|Smoke Child|Flow Test|Browser Child|Demo Child|MOCK_|fixture)'
                LIMIT 80
                """,
            )
            report["confirmedDemoCandidates"][f"{table}__markerHits"] = soft
            for row in soft:
                # avoid duplicate if already listed
                if any(p.get("id") == row["id"] and p.get("table") == table for p in report["proposedDeletionList"]):
                    continue
                # finance snapshot: scrub vs delete — flag separately
                if table == "finance_records" and (row.get("collection") or "") == "snapshot":
                    report["proposedDeletionList"].append(
                        {
                            "table": table,
                            "id": row["id"],
                            "collection": row.get("collection"),
                            "action": "scrub_or_review",
                            "reason": "Marker hit in finance snapshot — review before delete",
                            "risk": "high",
                            "requiresApproval": True,
                        }
                    )
                else:
                    report["proposedDeletionList"].append(
                        {
                            "table": table,
                            "id": row["id"],
                            "collection": row.get("collection"),
                            "public_id": row.get("public_id"),
                            "reason": "Body marker match (confirmed synthetic patterns)",
                            "risk": "medium",
                            "requiresApproval": True,
                        }
                    )

        # Collection counts for ops/hr/finance/audit/academics
        collections = {}
        for table in (
            "ops_records",
            "finance_records",
            "academics_records",
            "hr_records",
            "front_office_records",
            "audit_records",
        ):
            collections[table] = _rows(
                conn,
                f'SELECT collection, count(*)::int AS n FROM {table} GROUP BY 1 ORDER BY 1',
            )
        report["jsonCollectionCounts"] = collections

        # Remaining students (must preserve)
        report["unverifiedKeep"]["students"] = _rows(
            conn,
            "SELECT id::text, admission_number, full_name FROM students ORDER BY admission_number",
        )

        # Dependency checks for proposed calendar deletes
        dep_notes = []
        for item in report["proposedDeletionList"]:
            if item.get("table") != "calendar_events":
                continue
            # calendar_events typically standalone; confirm no FK children in information_schema
            fks = _rows(
                conn,
                """
                SELECT tc.table_name AS child_table, kcu.column_name AS child_column
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                JOIN information_schema.constraint_column_usage ccu
                  ON ccu.constraint_name = tc.constraint_name
                WHERE tc.constraint_type = 'FOREIGN KEY'
                  AND ccu.table_name = 'calendar_events'
                """,
            )
            dep_notes.append({"calendar_events_fk_children": fks})
            break
        report["dependencyNotes"] = dep_notes

        report["summary"] = {
            "proposedDeleteCount": len(report["proposedDeletionList"]),
            "calendarConfirmed": len(cal),
            "announcementsConfirmed": len(anns),
            "tasksConfirmed": len(tasks),
            "escalationsConfirmed": len(esc),
            "tcConfirmed": len(tc),
            "studentsMustPreserve": len(report["unverifiedKeep"]["students"]),
        }

    text_out = json.dumps(report, indent=2, default=str)
    print(text_out)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text_out, encoding="utf-8")
        print(f"Wrote {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
