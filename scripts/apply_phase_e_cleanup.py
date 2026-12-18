"""
Apply approved Phase E cleanup (E1–E14) against AWS RDS via tunnel.

Safeguards:
  - Tunnel localhost:15432 only
  - Verifies escalation esc_no 5 is [DEMO] before delete
  - Verifies EMP-DIR attendance bag is synthetic before delete
  - Does not touch students / users / roles / audit_logs / other calendar
  - Rolls back on unexpected counts
  - Finance snapshot: scrub residual demo strings only
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine.url import make_url

CAL_IDS = [
    "d4a4f08e-c93d-48e4-a037-1b58846f7928",  # CAL-DEMO-HOL
    "1b00b37b-98d2-4a4c-b13c-0bb3cff91aa4",  # CAL-DEMO-EXAM
]
ANN_ID = "d4ed9cbf-1e0b-4b57-8920-ce9a0b752858"  # AN-DEMO01
TASK_IDS = [
    "be5544e2-ea4b-44fb-acc6-050dd167da7e",
    "2280df26-5271-4a9b-b6fe-adb3f524425a",
]
ESC_ID = "d29d8399-5701-459b-8bc6-27ea3d5bc715"
FO_IDS = [
    "529c74c3-d5c8-41a9-ab00-9f46cf28bcbc",  # DEMO-FO-MGP-001
    "166693d2-20f3-48ed-a6ab-77df7d41448b",  # DEMO-FO-GRP-001
]
HR_IDS = [
    "c8bf6e07-eb7a-4f1b-a33a-97eb71cc2d33",  # DEMO-HR-EMP-001
    "6c271926-1249-4bda-912c-132529962b34",  # DEMO-HR-LV-001 leave
    "9bb9a908-cd17-463f-8979-2a6e456c3f1f",  # DEMO-HR-JOB-001
    "bed49187-741b-4d65-b54a-950a0f14a86b",  # ATT-SYNC-...-EMP-DIR-001
    "bfba17fa-4c5a-4a84-8cc3-b5c64af6b9ae",  # DEMO-HR-LV-001 leave-requests
]
FINANCE_SNAPSHOT_ID = "66a13718-81dc-42fe-9aad-664784fbf19f"

# Broader residual scrub for E14 (after prior A–D scrub)
SCRUB_RE = re.compile(
    r"(DEMO-ADM-\d+|ADM-DEMO-\d+|DEMO-ENQ-\d+|DEMO-EVE|CAL-DEMO[^\"]*|"
    r"AN-DEMO\d*|DEMO-FO-[^\"]*|DEMO-HR-[^\"]*|"
    r"Smoke Child[^\"]*|Flow Test Child|Browser Child|Demo Child[^\"]*|"
    r"Smoke|Flow\d*\s*Kid|browser\.parent@example\.com|flow\.parent@example\.com|"
    r"RECEIPT_SEND_MOCK_QUEUED|MOCK_QUEUED|\[removed-demo\])",
    re.I,
)


def load_url() -> str:
    path = Path(__file__).resolve().parents[1] / ".env.aws-tunnel"
    raw = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("DATABASE_URL="):
            raw = line.split("=", 1)[1].strip().strip('"').strip("'")
            break
    url = make_url(raw)
    if url.host not in ("127.0.0.1", "localhost") or int(url.port or 0) != 15432:
        raise SystemExit("ABORT: tunnel only")
    return raw


def scrub_json(obj):
    if isinstance(obj, dict):
        return {k: scrub_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        kept = []
        for item in obj:
            cleaned = scrub_json(item)
            if isinstance(cleaned, (dict, list)):
                blob = json.dumps(cleaned, default=str)
                if SCRUB_RE.search(blob) and _looks_demo_record(cleaned):
                    continue
                kept.append(cleaned)
            elif isinstance(cleaned, str) and SCRUB_RE.search(cleaned):
                continue
            else:
                kept.append(cleaned)
        return kept
    if isinstance(obj, str) and SCRUB_RE.search(obj):
        return SCRUB_RE.sub("[removed-demo]", obj)
    return obj


def _looks_demo_record(item) -> bool:
    if not isinstance(item, dict):
        return False
    blob = " ".join(
        str(item.get(k) or "")
        for k in (
            "id",
            "name",
            "studentName",
            "admissionNumber",
            "receiptNo",
            "reference",
            "title",
            "email",
            "shortName",
            "action",
            "employeeId",
            "employeeCode",
        )
    )
    return bool(SCRUB_RE.search(blob) or SCRUB_RE.search(json.dumps(item, default=str)[:500]))


def count(conn, sql: str, **params) -> int:
    return int(conn.execute(text(sql), params).scalar() or 0)


def main() -> int:
    eng = create_engine(load_url(), pool_pre_ping=True)
    report: dict = {"actions": [], "aborts": [], "before": {}, "after": {}}

    with eng.connect() as conn:
        # --- baseline counts ---
        report["before"] = {
            "students": count(conn, "SELECT count(*) FROM students"),
            "users": count(conn, "SELECT count(*) FROM users"),
            "calendar_events": count(conn, "SELECT count(*) FROM calendar_events"),
            "announcements": count(conn, "SELECT count(*) FROM announcements"),
            "tasks": count(conn, "SELECT count(*) FROM tasks"),
            "escalations": count(conn, "SELECT count(*) FROM escalations"),
            "front_office_records": count(conn, "SELECT count(*) FROM front_office_records"),
            "hr_records": count(conn, "SELECT count(*) FROM hr_records"),
            "finance_records": count(conn, "SELECT count(*) FROM finance_records"),
            "audit_logs": count(conn, "SELECT count(*) FROM audit_logs"),
            "role_permissions": count(conn, "SELECT count(*) FROM role_permissions"),
        }
        if report["before"]["students"] != 6:
            raise SystemExit(f"ABORT: expected 6 students, found {report['before']['students']}")

        # --- verify E1/E2 calendar codes ---
        for cid in CAL_IDS:
            row = conn.execute(
                text(
                    "SELECT code, title, description FROM calendar_events WHERE id = CAST(:id AS uuid)"
                ),
                {"id": cid},
            ).mappings().first()
            if row is None:
                report["aborts"].append(f"calendar missing {cid}")
                continue
            if not (
                str(row["code"] or "").startswith("CAL-DEMO")
                or "DEMO-EVE" in str(row["description"] or "")
                or str(row["title"] or "").startswith("Demo ")
            ):
                raise SystemExit(f"ABORT: calendar {cid} not confirmed demo: {dict(row)}")
            report["actions"].append({"verify": "calendar", "id": cid, "code": row["code"]})

        # --- verify E6 escalation ---
        esc = conn.execute(
            text(
                "SELECT esc_no, description, full_description, status "
                "FROM escalations WHERE id = CAST(:id AS uuid)"
            ),
            {"id": ESC_ID},
        ).mappings().first()
        if esc is None:
            raise SystemExit("ABORT: escalation E6 not found")
        desc = f"{esc['description'] or ''}\n{esc['full_description'] or ''}"
        if esc["esc_no"] != 5 or not re.search(r"\[DEMO\]|DEMO-EVE", desc, re.I):
            raise SystemExit(
                f"ABORT: escalation not confirmed demo esc_no={esc['esc_no']} desc={desc[:200]!r}"
            )
        report["actions"].append(
            {"verify": "escalation", "esc_no": esc["esc_no"], "description": esc["description"]}
        )

        # --- verify EMP-DIR attendance bag ---
        att = conn.execute(
            text(
                "SELECT public_id, collection, body::text AS body "
                "FROM hr_records WHERE id = CAST(:id AS uuid)"
            ),
            {"id": "bed49187-741b-4d65-b54a-950a0f14a86b"},
        ).mappings().first()
        if att is None:
            raise SystemExit("ABORT: EMP-DIR attendance hr_record missing")
        if att["collection"] != "attendance" or "EMP-DIR-001" not in str(att["public_id"] or ""):
            raise SystemExit(f"ABORT: attendance row not EMP-DIR synthetic: {att['public_id']}")
        if "EMP-DIR-001" not in (att["body"] or "") and "DEMO" not in (att["body"] or "").upper():
            # still require EMP-DIR marker in public_id which we already checked
            pass
        # Reject if it looks like a real staff biometric punch for a non-demo employee
        if re.search(r"EMP-20\d{2}-\d+", att["body"] or "") and "EMP-DIR-001" not in (
            att["body"] or ""
        ):
            raise SystemExit("ABORT: attendance body references genuine EMP codes unexpectedly")
        report["actions"].append(
            {
                "verify": "hr_attendance",
                "public_id": att["public_id"],
                "collection": att["collection"],
                "synthetic": True,
            }
        )

        # --- verify other HR / FO public_ids ---
        for hid in HR_IDS:
            row = conn.execute(
                text(
                    "SELECT public_id, collection FROM hr_records WHERE id = CAST(:id AS uuid)"
                ),
                {"id": hid},
            ).mappings().first()
            if row is None:
                raise SystemExit(f"ABORT: hr_record missing {hid}")
            pid = str(row["public_id"] or "")
            if not (
                pid.startswith("DEMO-HR")
                or "EMP-DIR-001" in pid
                or pid.startswith("ATT-SYNC")
            ):
                raise SystemExit(f"ABORT: hr_record {hid} public_id not demo: {pid}")
        for fid in FO_IDS:
            row = conn.execute(
                text(
                    "SELECT public_id, collection FROM front_office_records WHERE id = CAST(:id AS uuid)"
                ),
                {"id": fid},
            ).mappings().first()
            if row is None:
                raise SystemExit(f"ABORT: FO missing {fid}")
            if not str(row["public_id"] or "").startswith("DEMO-FO"):
                raise SystemExit(f"ABORT: FO {fid} not DEMO-FO")

        # expected deltas
        expected = {
            "calendar_events": report["before"]["calendar_events"] - 2,
            "announcements": report["before"]["announcements"] - 1,
            "tasks": report["before"]["tasks"] - 2,
            "escalations": report["before"]["escalations"] - 1,
            "front_office_records": report["before"]["front_office_records"] - 2,
            "hr_records": report["before"]["hr_records"] - 5,
            "students": 6,
            "users": report["before"]["users"],
            "finance_records": report["before"]["finance_records"],
            "role_permissions": report["before"]["role_permissions"],
        }

        try:
            def delete_ids(table: str, ids: list[str]) -> int:
                n = 0
                for i in ids:
                    n += conn.execute(
                        text(f"DELETE FROM {table} WHERE id = CAST(:id AS uuid)"),
                        {"id": i},
                    ).rowcount
                return n

            # E1–E2 calendar
            deleted_cal = delete_ids("calendar_events", CAL_IDS)
            if deleted_cal != 2:
                raise RuntimeError(f"calendar deleted {deleted_cal}, expected 2")

            # E3 announcement children then parent
            conn.execute(
                text(
                    "DELETE FROM announcement_replies WHERE announcement_id = CAST(:id AS uuid)"
                ),
                {"id": ANN_ID},
            )
            conn.execute(
                text(
                    "DELETE FROM announcement_responses WHERE announcement_id = CAST(:id AS uuid)"
                ),
                {"id": ANN_ID},
            )
            deleted_ann = delete_ids("announcements", [ANN_ID])
            if deleted_ann != 1:
                raise RuntimeError(f"announcement deleted {deleted_ann}, expected 1")

            # E4–E5 tasks
            for tid in TASK_IDS:
                conn.execute(
                    text("DELETE FROM task_events WHERE task_id = CAST(:id AS uuid)"),
                    {"id": tid},
                )
            deleted_tasks = delete_ids("tasks", TASK_IDS)
            if deleted_tasks != 2:
                raise RuntimeError(f"tasks deleted {deleted_tasks}, expected 2")

            # E6 escalation
            deleted_esc = delete_ids("escalations", [ESC_ID])
            if deleted_esc != 1:
                raise RuntimeError(f"escalation deleted {deleted_esc}, expected 1")

            # E7–E8 FO
            deleted_fo = delete_ids("front_office_records", FO_IDS)
            if deleted_fo != 2:
                raise RuntimeError(f"FO deleted {deleted_fo}, expected 2")

            # E9–E13 HR bags
            deleted_hr = delete_ids("hr_records", HR_IDS)
            if deleted_hr != 5:
                raise RuntimeError(f"hr_records deleted {deleted_hr}, expected 5")

            # E14 finance scrub
            snap = conn.execute(
                text(
                    "SELECT body FROM finance_records WHERE id = CAST(:id AS uuid) FOR UPDATE"
                ),
                {"id": FINANCE_SNAPSHOT_ID},
            ).scalar()
            if snap is None:
                raise RuntimeError("finance snapshot missing")
            body = snap if isinstance(snap, (dict, list)) else json.loads(snap)
            cleaned = scrub_json(body)
            conn.execute(
                text(
                    "UPDATE finance_records SET body = CAST(:body AS jsonb) "
                    "WHERE id = CAST(:id AS uuid)"
                ),
                {"id": FINANCE_SNAPSHOT_ID, "body": json.dumps(cleaned)},
            )

            # post counts inside txn
            after = {
                "students": count(conn, "SELECT count(*) FROM students"),
                "users": count(conn, "SELECT count(*) FROM users"),
                "calendar_events": count(conn, "SELECT count(*) FROM calendar_events"),
                "announcements": count(conn, "SELECT count(*) FROM announcements"),
                "tasks": count(conn, "SELECT count(*) FROM tasks"),
                "escalations": count(conn, "SELECT count(*) FROM escalations"),
                "front_office_records": count(conn, "SELECT count(*) FROM front_office_records"),
                "hr_records": count(conn, "SELECT count(*) FROM hr_records"),
                "finance_records": count(conn, "SELECT count(*) FROM finance_records"),
                "role_permissions": count(conn, "SELECT count(*) FROM role_permissions"),
            }
            report["after"] = after
            for key, want in expected.items():
                if after.get(key) != want:
                    raise RuntimeError(
                        f"unexpected count {key}: got {after.get(key)} want {want}"
                    )

            # residual demo markers should be gone for deleted patterns
            residual_cal = count(
                conn,
                "SELECT count(*) FROM calendar_events WHERE code ~* '^CAL-DEMO'",
            )
            if residual_cal:
                raise RuntimeError(f"residual CAL-DEMO rows: {residual_cal}")

            conn.commit()
            report["status"] = "committed"
        except Exception as exc:
            conn.rollback()
            report["status"] = "rolled_back"
            report["error"] = str(exc)
            print(json.dumps(report, indent=2, default=str))
            raise SystemExit(f"ABORT: rolled back — {exc}") from exc

        # finance residual soft check (post-commit)
        fin_body = conn.execute(
            text("SELECT body::text FROM finance_records WHERE id = CAST(:id AS uuid)"),
            {"id": FINANCE_SNAPSHOT_ID},
        ).scalar() or ""
        soft_hits = sorted(
            set(
                re.findall(
                    r"DEMO-[A-Z0-9-]+|Smoke Child|Flow Test|Browser Child|CAL-DEMO|AN-DEMO|DEMO-FO|DEMO-HR",
                    fin_body,
                    flags=re.I,
                )
            )
        )
        report["financeSoftHitsAfter"] = soft_hits
        report["audit_logs_after"] = count(conn, "SELECT count(*) FROM audit_logs")

    out = Path(__file__).resolve().parents[2] / "local" / "credentials" / "aws-phase-e-apply-result.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(json.dumps(report, indent=2, default=str))
    print(f"Wrote {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
