"""Build the LOCAL production candidate V2 from the verified V1 candidate (V1 is only a read-only template).

    python -m scripts.make_candidate_v2            # create qmis_erp_production_candidate_v2 and migrate it
    python -m scripts.make_candidate_v2 --verify   # compare V2 with V1 (counts, revisions) without changing anything

V2 = V1 data + Alembic ``0033_temp_credential_expiry`` (adds the nullable ``users.temp_password_expires_at``).
No credential is changed here: staff passwords stay exactly as in V1 until the credential cutover is approved
(see scripts/reissue_staff_credentials.py). No dump is produced by this script.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1]
BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
V1, V2 = "qmis_erp_production_candidate", "qmis_erp_production_candidate_v2"


def _base():
    return make_url(dotenv_values(BACKEND / ".env")["DATABASE_URL"])


def _pg(base, *args):
    env = dict(os.environ, PGPASSWORD=base.password or "")
    flags = ["-h", base.host, "-p", str(base.port or 5432), "-U", base.username, "--no-password"]
    return subprocess.run([str(BIN / args[0]), *flags, *args[1:]], env=env, capture_output=True, text=True)


def _engine(base, name):
    return create_engine(base.set(database=name))


def _counts(eng):
    with eng.connect() as c:
        names = [r[0] for r in c.execute(text("select tablename from pg_tables where schemaname='public' order by 1"))]
        return {t: c.execute(text(f'select count(*) from "{t}"')).scalar() for t in names}


def _revision(eng):
    with eng.connect() as c:
        return c.execute(text("select version_num from alembic_version")).scalar()


def _has_column(eng):
    with eng.connect() as c:
        return bool(c.execute(text(
            "select 1 from information_schema.columns where table_name='users' and column_name='temp_password_expires_at'"
        )).first())


def verify(base) -> bool:
    e1, e2 = _engine(base, V1), _engine(base, V2)
    c1, c2 = _counts(e1), _counts(e2)
    diff = {k: (c1.get(k), c2.get(k)) for k in set(c1) | set(c2) if c1.get(k) != c2.get(k) and k != "alembic_version"}
    r1, r2 = _revision(e1), _revision(e2)
    with e2.connect() as c:
        pending = c.execute(text("select count(*) from users where temp_password_expires_at is not null")).scalar()
    ok = (r1 == "0032_essl_device_requests" and r2 == "0033_temp_credential_expiry" and not diff
          and not _has_column(e1) and _has_column(e2) and pending == 0)
    print(f"V1 revision={r1} (column present: {_has_column(e1)}) | V2 revision={r2} (column present: {_has_column(e2)})")
    print(f"tables compared={len(c1)} row-count differences={diff or 'none'} | V2 users with an expiry set={pending}")
    print("V2 verification:", "PASS" if ok else "FAIL")
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    base = _base()
    if a.verify:
        return 0 if verify(base) else 1
    exists = _pg(base, "psql.exe", "-d", "postgres", "-Atc", f"select 1 from pg_database where datname='{V2}'")
    if exists.stdout.strip() == "1":
        print(f"{V2} already exists; refusing to overwrite. Drop it deliberately first if you want to rebuild.")
        return 1
    r = _pg(base, "createdb.exe", "-T", V1, V2)
    if r.returncode:
        print("createdb failed:", r.stderr.strip())
        return r.returncode
    env = dict(
        os.environ, ENVIRONMENT="development", QMIS_ENV_FILE="__none__.env",
        DATABASE_URL=base.set(database=V2).render_as_string(hide_password=False),
    )
    up = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=BACKEND, env=env, capture_output=True, text=True)
    print("alembic upgrade:", "ok" if up.returncode == 0 else up.stderr[-400:])
    if up.returncode:
        return up.returncode
    return 0 if verify(base) else 1


if __name__ == "__main__":
    raise SystemExit(main())
