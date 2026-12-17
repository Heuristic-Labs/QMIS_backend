"""Reissue temporary staff credentials in a LOCAL database (dry run by default).

    python -m scripts.reissue_staff_credentials --database qmis_erp_production_candidate_v2 --all-hr-staff
    python -m scripts.reissue_staff_credentials --database NAME --emails-file local/affected.txt
    python -m scripts.reissue_staff_credentials --database NAME --all-hr-staff --apply --approval-ref "<who/when>"

* Dry run is the default and prints only counts. ``--apply`` additionally requires ``--approval-ref``.
* Targets only a local PostgreSQL server (localhost:5432) or SQLite; it refuses any other host, including the
  AWS tunnel port. Using it on AWS needs a separate, explicit approval and a code change.
* Never prints a password, hash or token. The delivery file (one record per person) is written under the
  git-ignored ``local/credentials/`` folder; deliver each record to that person individually, then delete it.
* Skips inactive accounts (never reactivates), accounts whose password was already changed (never overwritten)
  and the central administrators (unless ``--include-admins``).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
LOCAL_CREDS = REPO / "local" / "credentials"


def _target_url(database: str) -> str:
    base = dotenv_values(BACKEND / ".env").get("DATABASE_URL") or os.environ.get("DATABASE_URL", "")
    url = make_url(base)
    if url.drivername.startswith("sqlite"):
        raise SystemExit("Use a PostgreSQL database name.")
    if url.host not in ("localhost", "127.0.0.1") or (url.port or 5432) != 5432:
        raise SystemExit("ABORT: only a local PostgreSQL server (localhost:5432) is allowed for this script.")
    return url.set(database=database).render_as_string(hide_password=False)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database", required=True, help="local database name (explicit; no default)")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--all-hr-staff", action="store_true", help="every login mapped to an HR employee")
    group.add_argument("--emails-file", help="text file, one login e-mail per line")
    ap.add_argument("--include-admins", action="store_true", help="also allow logins without an HR mapping")
    ap.add_argument("--ttl-hours", type=int, default=72)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--approval-ref", default="")
    args = ap.parse_args()
    if args.apply and not args.approval_ref.strip():
        raise SystemExit("--apply requires --approval-ref (who approved, and when).")

    url = _target_url(args.database)
    os.environ.update(
        ENVIRONMENT="development", DATABASE_URL=url, QMIS_ENV_FILE="__none__.env",
        TEMP_PASSWORD_TTL_HOURS=str(args.ttl_hours),
    )
    from app.core.config import get_settings

    assert make_url(get_settings().database_url).database == args.database, "settings are not on the requested database"
    from app.core.database import SessionLocal
    from app.services.credential_reissue import apply_reissue, plan_reissue

    emails = None
    if args.emails_file:
        emails = Path(args.emails_file).read_text(encoding="utf-8").split()
    with SessionLocal() as db:
        plan = plan_reissue(db, emails, include_admins=args.include_admins)
        print(f"database={args.database} mode={'APPLY' if args.apply else 'DRY-RUN'} {plan.counts()}")
        if not args.apply:
            print("Nothing changed. Re-run with --apply --approval-ref to reissue.")
            return 0
        records = apply_reissue(db, plan, approval_ref=args.approval_ref)
    LOCAL_CREDS.mkdir(parents=True, exist_ok=True)
    out = LOCAL_CREDS / f"reissue-{args.database}-{dt.datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps({"accounts": records}, indent=2), encoding="utf-8")
    print(f"reissued={len(records)}; delivery file (contains plaintext, git-ignored): {out.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
