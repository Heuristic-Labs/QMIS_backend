"""READ-ONLY comparison of the AWS RDS database (through the SSM tunnel) with the production candidate.

Prerequisites (not done yet - AWS authentication is blocked):
  1. SSM port-forward to RDS is open on localhost:15432.
  2. The password is exported for this shell only:  $env:AWS_DB_URL = "postgresql+psycopg://USER:ENCODED_PW@localhost:15432/DBNAME?sslmode=require"

    python -m scripts.aws_compare_readonly

Safety:
  * Refuses any URL that is not localhost:15432 (the tunnel) - never talks to RDS directly.
  * Every AWS session is opened with ``default_transaction_read_only=on``; only SELECTs are issued.
  * Never prints the URL, passwords, hashes or full e-mail addresses (masked, with counts only).
  * Candidate is read only too (it is never opened by the application).
"""

from __future__ import annotations

import os
import sys
from collections import Counter

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

CANDIDATE_DB = "qmis_erp_production_candidate_v2"  # override with CANDIDATE_DB_NAME

# Tables whose row counts matter for "what lives only in AWS".
KEY_TABLES = [
    "users", "hr_employees", "students", "guardians", "admissions", "fee_payments", "fee_ledger_entries",
    "attendance_records", "student_attendance", "marks", "exams", "timetable_entries", "teacher_allocations",
    "audit_logs", "transport_routes", "transport_vehicles", "essl_device_requests",
]


def mask(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    return f"{local[:2]}***@{domain}"


def aws_engine():
    raw = os.environ.get("AWS_DB_URL", "")
    if not raw:
        raise SystemExit("AWS_DB_URL is not set (see the module docstring).")
    url = make_url(raw)
    if url.host not in ("localhost", "127.0.0.1") or url.port != 15432:
        raise SystemExit("ABORT: AWS_DB_URL must point at the SSM tunnel on localhost:15432.")
    # 127.0.0.1 explicitly: "localhost" may resolve to ::1 first, and the SSM plugin only listens on IPv4.
    return create_engine(
        url.set(host="127.0.0.1"),
        connect_args={"options": "-c default_transaction_read_only=on", "connect_timeout": 15},
    )


def candidate_engine():
    """Local candidate (default: V2). Connection details come from backend/.env; never printed."""
    from pathlib import Path

    from dotenv import dotenv_values

    raw = os.environ.get("CANDIDATE_DB_URL") or dotenv_values(Path(__file__).resolve().parents[1] / ".env").get("DATABASE_URL")
    base = make_url(raw)
    if base.host not in ("localhost", "127.0.0.1") or (base.port or 5432) != 5432:
        raise SystemExit("ABORT: the candidate must be the LOCAL PostgreSQL server (localhost:5432).")
    name = os.environ.get("CANDIDATE_DB_NAME", CANDIDATE_DB)
    return create_engine(
        URL.create(base.drivername, base.username, base.password, base.host, base.port, name),
        connect_args={"options": "-c default_transaction_read_only=on"},
    )


def tables(c) -> dict[str, int]:
    names = [r[0] for r in c.execute(text("select tablename from pg_tables where schemaname='public' order by 1"))]
    return {t: c.execute(text(f'select count(*) from "{t}"')).scalar() for t in names}


def one(c, sql, **kw):
    return c.execute(text(sql), kw).fetchall()


def main() -> int:
    aws, cand = aws_engine(), candidate_engine()
    with aws.connect() as a, cand.connect() as k:
        print("== Server ==")
        print("database:", one(a, "select current_database()")[0][0], "| version:", one(a, "show server_version")[0][0])
        print("read-only session:", one(a, "show transaction_read_only")[0][0])

        print("== Alembic revision ==")
        ra = one(a, "select version_num from alembic_version")
        rk = one(k, "select version_num from alembic_version")
        print("aws:", [r[0] for r in ra], "| candidate:", [r[0] for r in rk], "| equal:", ra == rk)

        print("== Schema difference (tables / columns) ==")
        ta, tk = tables(a), tables(k)
        print("tables only in AWS:", sorted(set(ta) - set(tk)))
        print("tables only in candidate:", sorted(set(tk) - set(ta)))
        cols = "select table_name, column_name, data_type from information_schema.columns where table_schema='public'"
        ca, ck = {tuple(r) for r in one(a, cols)}, {tuple(r) for r in one(k, cols)}
        print("column differences (AWS-only / candidate-only):", len(ca - ck), "/", len(ck - ca))
        for row in sorted(ca - ck)[:25]:
            print("  aws-only:", row)
        for row in sorted(ck - ca)[:25]:
            print("  candidate-only:", row)

        print("== Row counts (AWS vs candidate) ==")
        for t in sorted(set(ta) | set(tk)):
            if ta.get(t) != tk.get(t) or t in KEY_TABLES:
                print(f"  {t:36} aws={ta.get(t)!s:>8} candidate={tk.get(t)!s:>8}")

        print("== Users / roles / permissions ==")
        ua = {r[0].lower(): r[1] for r in one(a, "select u.email, r.code from users u join roles r on r.id=u.role_id")}
        uk = {r[0].lower(): r[1] for r in one(k, "select u.email, r.code from users u join roles r on r.id=u.role_id")}
        both = set(ua) & set(uk)
        print(f"users aws={len(ua)} candidate={len(uk)} in both={len(both)}")
        print("role differs for same email:", sum(ua[e] != uk[e] for e in both))
        only_aws = sorted(set(ua) - set(uk))
        print("AWS-only users by role:", dict(Counter(ua[e] for e in only_aws)))
        print("AWS-only users (masked, max 40):", [mask(e) for e in only_aws[:40]])
        print("demo-domain accounts in AWS (@qmis.edu):", sum(e.endswith("@qmis.edu") for e in ua))
        print("candidate-only users (to be added):", len(set(uk) - set(ua)))
        pq = "select r.code, count(*) from role_permissions rp join roles r on r.id=rp.role_id group by 1 order by 1"
        pa, pk = dict(one(a, pq)), dict(one(k, pq))
        print("role permission-count differences:", {r: (pa.get(r), pk.get(r)) for r in set(pa) | set(pk) if pa.get(r) != pk.get(r)})
        print("AWS users still must_change_password / inactive:",
              one(a, "select count(*) filter (where must_change_password), count(*) filter (where not is_active) from users")[0])

        # Hashes are never printed. Whether an AWS password equals the Excel password is checked separately
        # (bcrypt verify against the client file) as part of reviewing the 18-account SQL, not here.
    return 0


if __name__ == "__main__":
    sys.exit(main())
