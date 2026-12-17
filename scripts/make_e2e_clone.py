"""Create a DISPOSABLE clone of the sanitized production candidate for browser/E2E testing.

    python -m scripts.make_e2e_clone            # creates qmis_erp_e2e_clone_<timestamp>
    python -m scripts.make_e2e_clone --drop NAME

* The candidate (``qmis_erp_production_candidate``) is only used as a read-only template source.
* The new database name always contains ``_clone`` so ``app.core.db_identity`` accepts it.
* A git-ignored ``backend/.env.e2e-clone`` is written for ``QMIS_ENV_FILE`` (development mode so the harness'
  demo logins are seeded INSIDE THE CLONE ONLY, integrations in demo mode, ADMS off). No credential is printed.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.db_identity import assert_safe_test_database  # noqa: E402

BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
TEMPLATE = "qmis_erp_production_candidate"
BACKEND = Path(__file__).resolve().parents[1]


def _base():
    return make_url(dotenv_values(BACKEND / ".env")["DATABASE_URL"])


def _pg(base, *args):
    env = dict(os.environ, PGPASSWORD=base.password or "")
    flags = ["-h", base.host, "-p", str(base.port or 5432), "-U", base.username, "--no-password"]
    return subprocess.run([str(BIN / args[0]), *flags, *args[1:]], env=env, capture_output=True, text=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--drop", help="drop a previously created clone (must contain _clone)")
    ap.add_argument("--template", default=TEMPLATE, choices=[TEMPLATE, TEMPLATE + "_v2"],
                    help="candidate to clone (read-only template source)")
    a = ap.parse_args()
    base = _base()
    if a.drop:
        assert "_clone" in a.drop, "refusing to drop a database that is not a clone"
        r = _pg(base, "dropdb.exe", "--if-exists", a.drop)
        print("dropped" if r.returncode == 0 else r.stderr.strip())
        return r.returncode
    name = "qmis_erp_e2e_clone_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    url = base.set(database=name)
    assert_safe_test_database(url.render_as_string(hide_password=False))
    r = _pg(base, "createdb.exe", "-T", a.template, name)
    if r.returncode:
        print("createdb failed:", r.stderr.strip())
        return r.returncode
    env_file = BACKEND / ".env.e2e-clone"
    env_file.write_text(
        "ENVIRONMENT=development\n"
        f"DATABASE_URL={url.render_as_string(hide_password=False)}\n"
        "JWT_SECRET=e2e-clone-only-not-a-real-secret-0123456789abcdef\n"
        "OTP_DEBUG=true\n"
        "CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173\n"
        "INTEGRATIONS_MODE=demo\n"
        "ESSL_ADMS_ENABLED=false\nRFID_IMPORT_ENABLED=false\nATTENDANCE_AUTO_SYNC_ENABLED=false\nESSL_AGENT_TOKEN=\n",
        encoding="utf-8",
    )
    print("clone:", name)
    print("env file:", env_file.name, "(git-ignored)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
