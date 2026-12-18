"""Fresh AWS production backup + checksum + pg_restore -l + disposable restore verify.

Stops with non-zero exit if any step fails. Uses tunnel localhost:15432 only.
Does not modify production data.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from sqlalchemy.engine.url import make_url

ROOT = Path(__file__).resolve().parents[2]
BACKEND = Path(__file__).resolve().parents[1]
BACKUP_DIR = ROOT / "local" / "backups"
PG_BIN = Path(r"C:\Program Files\PostgreSQL\18\bin")
STAMP = datetime.now().strftime("%Y%m%d_%H%M%S")
DUMP_NAME = f"qmis_erp_pre_phase_e_{STAMP}.dump"
DISPOSABLE_DB = f"qmis_erp_phase_e_verify_{STAMP}"


def load_url() -> str:
    raw = (os.environ.get("AWS_DB_URL") or os.environ.get("DATABASE_URL") or "").strip()
    if not raw:
        env_file = BACKEND / ".env.aws-tunnel"
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("DATABASE_URL="):
                raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                break
    if not raw:
        raise SystemExit("Set DATABASE_URL / .env.aws-tunnel")
    url = make_url(raw)
    if url.host not in ("127.0.0.1", "localhost") or int(url.port or 0) != 15432:
        raise SystemExit("ABORT: must use tunnel 127.0.0.1:15432")
    return raw


def parse_pg(url: str) -> dict:
    # sqlalchemy URL may use postgresql+psycopg
    cleaned = url.replace("postgresql+psycopg://", "postgresql://").replace(
        "postgresql+psycopg2://", "postgresql://"
    )
    u = urlparse(cleaned)
    return {
        "host": u.hostname or "127.0.0.1",
        "port": str(u.port or 5432),
        "user": unquote(u.username or ""),
        "password": unquote(u.password or ""),
        "dbname": (u.path or "/").lstrip("/") or "postgres",
    }


def run(cmd: list[str], env: dict, *, check: bool = True) -> subprocess.CompletedProcess:
    print("+", " ".join(cmd[:6]), "..." if len(cmd) > 6 else "")
    return subprocess.run(cmd, env=env, check=check, capture_output=True, text=True)


def main() -> int:
    raw = load_url()
    pg = parse_pg(raw)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    dump_path = BACKUP_DIR / DUMP_NAME
    sha_path = BACKUP_DIR / f"{DUMP_NAME}.sha256.txt"

    env = os.environ.copy()
    env["PGPASSWORD"] = pg["password"]
    env["PGSSLMODE"] = env.get("PGSSLMODE", "prefer")

    pg_dump = str(PG_BIN / "pg_dump.exe")
    pg_restore = str(PG_BIN / "pg_restore.exe")
    psql = str(PG_BIN / "psql.exe")

    # 1) dump
    run(
        [
            pg_dump,
            "-h",
            pg["host"],
            "-p",
            pg["port"],
            "-U",
            pg["user"],
            "-d",
            pg["dbname"],
            "-Fc",
            "-f",
            str(dump_path),
        ],
        env,
    )
    size = dump_path.stat().st_size
    if size < 10_000:
        raise SystemExit(f"ABORT: dump too small ({size} bytes)")

    # 2) sha256
    h = hashlib.sha256()
    with dump_path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    digest = h.hexdigest()
    sha_path.write_text(f"{digest}  {DUMP_NAME}\nsize={size}\n", encoding="utf-8")
    print(f"DUMP={dump_path}")
    print(f"SIZE={size}")
    print(f"SHA256={digest}")

    # 3) pg_restore --list
    listed = run([pg_restore, "-l", str(dump_path)], env)
    toc_lines = [ln for ln in listed.stdout.splitlines() if ln.strip() and not ln.strip().startswith(";")]
    if len(toc_lines) < 20:
        raise SystemExit(f"ABORT: TOC too short ({len(toc_lines)} entries)")
    print(f"TOC_ENTRIES={len(toc_lines)}")

    # 4) restore into disposable DB on same tunnel server (postgres maintenance DB)
    run(
        [
            psql,
            "-h",
            pg["host"],
            "-p",
            pg["port"],
            "-U",
            pg["user"],
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            f'CREATE DATABASE "{DISPOSABLE_DB}"',
        ],
        env,
    )
    restore = run(
        [
            pg_restore,
            "-h",
            pg["host"],
            "-p",
            pg["port"],
            "-U",
            pg["user"],
            "-d",
            DISPOSABLE_DB,
            "--no-owner",
            "--no-acl",
            str(dump_path),
        ],
        env,
        check=False,
    )
    # pg_restore can exit 1 for non-fatal warnings; verify table counts instead
    check = run(
        [
            psql,
            "-h",
            pg["host"],
            "-p",
            pg["port"],
            "-U",
            pg["user"],
            "-d",
            DISPOSABLE_DB,
            "-t",
            "-A",
            "-c",
            "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE';"
            "SELECT count(*) FROM users;"
            "SELECT count(*) FROM students;"
            "SELECT count(*) FROM calendar_events;",
        ],
        env,
    )
    counts = [ln.strip() for ln in check.stdout.splitlines() if ln.strip()]
    print(f"RESTORE_EXIT={restore.returncode}")
    print(f"DISPOSABLE_DB={DISPOSABLE_DB}")
    print(f"VERIFY_COUNTS_tables_users_students_calendar={counts}")
    if len(counts) < 4 or int(counts[0]) < 40 or int(counts[1]) < 100:
        # drop disposable and fail
        run(
            [
                psql,
                "-h",
                pg["host"],
                "-p",
                pg["port"],
                "-U",
                pg["user"],
                "-d",
                "postgres",
                "-c",
                f'DROP DATABASE IF EXISTS "{DISPOSABLE_DB}"',
            ],
            env,
            check=False,
        )
        raise SystemExit("ABORT: disposable restore verification failed")

    # leave disposable DB for optional inspection; print drop hint
    print("BACKUP_AND_RESTORE_OK=1")
    print(f"DROP_HINT=DROP DATABASE \"{DISPOSABLE_DB}\";")
    # write machine-readable summary
    summary = BACKUP_DIR / f"qmis_erp_pre_phase_e_{STAMP}.verify.txt"
    summary.write_text(
        "\n".join(
            [
                f"dump={dump_path}",
                f"size={size}",
                f"sha256={digest}",
                f"toc_entries={len(toc_lines)}",
                f"disposable_db={DISPOSABLE_DB}",
                f"restore_exit={restore.returncode}",
                f"tables={counts[0]}",
                f"users={counts[1]}",
                f"students={counts[2]}",
                f"calendar_events={counts[3]}",
                "status=OK",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(exc.stdout or "", file=sys.stderr)
        print(exc.stderr or "", file=sys.stderr)
        raise SystemExit(f"ABORT: command failed: {exc.cmd[0]}")
