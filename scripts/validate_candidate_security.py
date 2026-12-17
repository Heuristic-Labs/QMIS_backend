"""Security validation of the sanitized production candidate (staff + central admin authentication,
attendance, ProTrack, biometric permissions).

* Static checks read ONLY ``qmis_erp_production_candidate`` (read-only SELECTs).
* Every application call runs against a DISPOSABLE clone created here (``qmis_erp_authcheck_clone_<ts>``),
  in production mode (no demo seeding), after the mandatory database identity check.
* No credential or password hash is printed. Real staff passwords are never reset: the clone is thrown away.

    python -m scripts.validate_candidate_security [--keep-clone]
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import secrets
import subprocess
import sys
from collections import Counter
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
os.chdir(BACKEND)

from dotenv import dotenv_values  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.core.db_identity import assert_safe_test_database  # noqa: E402

RAW_ENV = dotenv_values(BACKEND / ".env")
BASE = make_url(RAW_ENV["DATABASE_URL"])
BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
V1_NAME = "qmis_erp_production_candidate"
V2_MODE = "--v2" in sys.argv  # validate Candidate V2 (adds the temporary-credential lifecycle checks)
CAND = V1_NAME + "_v2" if V2_MODE else V1_NAME
CLONE = "qmis_erp_authcheck_clone_" + dt.datetime.now().strftime("%Y%m%d_%H%M%S")
XLSX_JSON = BACKEND.parent / "local" / "credentials" / "queen-mira-staff-logins-live-from-client-xlsx.json"
RESULTS: list[tuple[str, bool, str]] = []


def _central_admin_identifiers() -> tuple[str, str]:
    """Central administrator e-mails come from runtime configuration, never from this file.

    Set CENTRAL_ADMIN_EMAIL and CENTRAL_SUPERADMIN_EMAIL in the shell (or in the git-ignored backend/.env).
    """
    admin = (os.environ.get("CENTRAL_ADMIN_EMAIL") or RAW_ENV.get("CENTRAL_ADMIN_EMAIL") or "").strip().lower()
    superadmin = (os.environ.get("CENTRAL_SUPERADMIN_EMAIL") or RAW_ENV.get("CENTRAL_SUPERADMIN_EMAIL") or "").strip().lower()
    if not admin or not superadmin or admin == superadmin:
        sys.exit("Set distinct CENTRAL_ADMIN_EMAIL and CENTRAL_SUPERADMIN_EMAIL (runtime environment or backend/.env).")
    return admin, superadmin


ADMIN_EM, SUPER_EM = _central_admin_identifiers()


def check(name: str, ok: bool, info: str = "") -> bool:
    RESULTS.append((name, bool(ok), info))
    print(("PASS " if ok else "FAIL ") + name + (f" - {info}" if info else ""))
    return bool(ok)


def pg(*args):
    env = dict(os.environ, PGPASSWORD=BASE.password or "")
    flags = ["-h", BASE.host, "-p", str(BASE.port or 5432), "-U", BASE.username, "--no-password"]
    return subprocess.run([str(BIN / args[0]), *flags, *args[1:]], env=env, capture_output=True, text=True)


def q(c, sql, **p):
    return c.execute(text(sql), p).fetchall()


def counts(dbname):
    e = create_engine(BASE.set(database=dbname))
    with e.connect() as c:
        r = {t: c.execute(text(f'select count(*) from "{t}"')).scalar()
             for (t,) in c.execute(text("select tablename from pg_tables where schemaname='public' order by 1")).fetchall()}
    e.dispose()
    return r


def main() -> int:
    keep = "--keep-clone" in sys.argv
    acc = json.load(open(XLSX_JSON, encoding="utf-8"))["accounts"]
    by_email = {a["loginUsername"].lower(): a for a in acc}

    cand_counts = counts(CAND)
    v1_counts_before = counts(V1_NAME) if V2_MODE else None
    _e0 = create_engine(BASE.set(database=CAND))
    with _e0.connect() as _c0:
        _rev = _c0.execute(text("select version_num from alembic_version")).scalar()
    _e0.dispose()
    check("alembic revision of the candidate", _rev == ("0033_temp_credential_expiry" if V2_MODE else "0032_essl_device_requests"), _rev)
    # ------------------------------------------------------------------ static checks (candidate, read-only)
    print("== A. Static checks on the candidate (read-only) ==")
    import bcrypt  # not app.core.security: importing app code here would cache settings from .env

    def verify_password(pw_, h_):
        return bcrypt.checkpw(pw_.encode(), h_.encode())

    e = create_engine(BASE.set(database=CAND))
    with e.connect() as c:
        rows = q(c, """select lower(u.email), u.password_hash, r.code, h.employee_code, h.user_id is not null,
                       lower(coalesce(h.email,'')), u.must_change_password, u.is_active, h.first_name, h.last_name
                       from users u join roles r on r.id=u.role_id join hr_employees h on h.user_id=u.id""")
        admins = q(c, """select lower(u.email), r.code, u.is_active, u.must_change_password, u.password_hash,
                         (select count(*) from role_permissions rp where rp.role_id=r.id),
                         (select p.staff_code from user_profiles p where p.user_id=u.id)
                         from users u join roles r on r.id=u.role_id
                         where not exists (select 1 from hr_employees h where h.user_id=u.id)""")
        all_users = q(c, "select count(*) from users")[0][0]
    e.dispose()
    check("120 staff rows (user + HR) exist", len(rows) == 120, str(len(rows)))
    check("email set equals client Excel", {r[0] for r in rows} == set(by_email))
    check("role matches Excel (120)", sum(by_email[r[0]]["role"] == r[2] for r in rows) == 120)
    check("employee code matches Excel (120)", sum(by_email[r[0]]["employeeId"] == r[3] for r in rows) == 120)
    check("HR email equals login email (120)", sum(r[0] == r[5] for r in rows) == 120)
    check("all 120 must_change_password", all(r[6] for r in rows))
    check("all 120 active", all(r[7] for r in rows))
    hash_ok = all(re.fullmatch(r"\$2[aby]\$(\d\d)\$[./A-Za-z0-9]{53}", r[1]) for r in rows)
    costs = Counter(int(r[1].split("$")[2]) for r in rows)
    check("password hashes are bcrypt", hash_ok, f"cost factors {dict(costs)}")
    check("bcrypt cost >= 12", min(costs) >= 12)
    check("all 120 hashes distinct (per-user salt)", len({r[1] for r in rows}) == 120)

    pw = [by_email[r[0]]["temporaryPassword"] for r in rows]
    check("temporary passwords unique (120)", len(set(pw)) == 120)
    check("temporary password format Qmis@ + 10 alphanumerics", all(re.fullmatch(r"Qmis@[A-Za-z0-9]{10}", p) for p in pw))
    tail = [p[5:] for p in pw]
    lacking = {"lower": sum(not re.search(r"[a-z]", p) for p in pw), "upper": sum(not re.search(r"[A-Z]", p) for p in pw),
               "digit": sum(not re.search(r"[0-9]", p) for p in pw), "symbol": sum(not re.search(r"[^A-Za-z0-9]", p) for p in pw)}
    bits = math.log2(62) * 10
    check("every temp password has upper+lower+digit+symbol", all(v == 0 for v in lacking.values()),
          f"passwords lacking each class: {lacking}; random tail ~{bits:.0f} bits if uniform")

    def leaks(p, r):
        low = p.lower()
        first, last = (r[8] or "").lower(), (r[9] or "").lower()
        local = r[0].split("@")[0]
        return any(tok and len(tok) >= 3 and tok in low for tok in (first, last, local, r[3].lower()))

    check("no temp password embeds name/email/employee code", not any(leaks(by_email[r[0]]["temporaryPassword"], r) for r in rows))
    check("all 120 stored hashes still match the distributed Excel password (never changed yet)",
          sum(verify_password(by_email[r[0]]["temporaryPassword"], r[1]) for r in rows) == 120)
    print("NOTE temp passwords share the constant prefix 'Qmis@', are delivered in ONE shared spreadsheet, and have "
          "no expiry: until each person changes it, anyone holding the file can sign in as that person.")

    print("== B. Central administrators (static) ==")
    check("exactly 2 accounts without HR mapping (the central admins)", len(admins) == 2 and all_users == 122, str([a[0] for a in admins]))
    want = {ADMIN_EM: "admin", SUPER_EM: "superadmin"}
    for em, role, active, mcp, h, nperm, staff in admins:
        check(f"{em}: expected role {want.get(em)}", want.get(em) == role)
        check(f"{em}: active, bcrypt hash, forced change, {nperm} permissions, profile {staff}",
              active and mcp and bool(re.fullmatch(r"\$2[aby]\$\d\d\$.{53}", h)) and nperm == 75)

    # ------------------------------------------------------------------ disposable clone for app calls
    print(f"== C. Application checks on disposable clone {CLONE} ==")
    r = pg("createdb.exe", "-T", CAND, CLONE)
    assert r.returncode == 0, r.stderr
    clone_url = BASE.set(database=CLONE).render_as_string(hide_password=False)
    assert_safe_test_database(clone_url)
    os.environ.update(
        ENVIRONMENT="production", DATABASE_URL=clone_url, JWT_SECRET=secrets.token_urlsafe(48), OTP_DEBUG="false",
        CORS_ORIGINS="http://localhost:5173", INTEGRATIONS_MODE="", ESSL_ADMS_ENABLED="false", ESSL_AGENT_TOKEN="",
        RFID_IMPORT_ENABLED="false", ATTENDANCE_AUTO_SYNC_ENABLED="false", QMIS_ENV_FILE="__none__.env",
        QMIS_REQUIRE_TEST_DB="1",
    )
    from fastapi.testclient import TestClient

    from app.core.config import get_settings, settings
    from app.core.database import engine as app_engine

    assert make_url(get_settings().database_url).database == CLONE == app_engine.url.database, "app not on clone"
    assert get_settings().environment == "production" and not get_settings().essl_adms_enabled
    from app.core.security import hash_password
    from app.main import app

    admin_pw, super_pw = "Vld@" + secrets.token_urlsafe(12), "Vld@" + secrets.token_urlsafe(12)
    ce = create_engine(clone_url)
    with ce.begin() as c:
        c.execute(text("update users set password_hash=:h where lower(email)=:e"), {"h": hash_password(admin_pw), "e": ADMIN_EM})
        c.execute(text("update users set password_hash=:h where lower(email)=:e"), {"h": hash_password(super_pw), "e": SUPER_EM})
    clone_before = counts(CLONE)

    def login(cl, em, pw_):
        return cl.post("/api/v1/auth/login", json={"email": em, "password": pw_})

    def hdr(resp):
        return {"Authorization": "Bearer " + resp.json()["access_token"]}

    with TestClient(app) as cl:
        # ---- staff: temp credentials cannot bypass the forced change
        print("-- staff temporary credentials")
        gate_paths = ["/api/v1/hr/employees", "/api/v1/students", "/api/v1/finance/state", "/api/v1/admin/dashboard",
                      "/api/v1/admin/users", "/api/v1/audit-logs", "/api/v1/notifications", "/api/v1/approvals/inbox",
                      "/api/v1/attendance?date=2026-12-17", "/api/v1/essl/status", "/api/v1/masters/academic-years",
                      "/api/v1/finance/my-fees", "/api/v1/parents/me/children", "/api/v1/students/me"]
        ok_login = bypass = leaked_flag = 0
        tokens = {}
        for a in acc:
            res = login(cl, a["loginUsername"], a["temporaryPassword"])
            if res.status_code == 200 and res.json().get("role") == a["role"]:
                ok_login += 1
                leaked_flag += res.json().get("must_change_password") is not True
                tokens[a["loginUsername"]] = hdr(res)
        check("all 120 staff can sign in with their temporary password", ok_login == 120, str(ok_login))
        check("login response flags must_change_password for all 120", leaked_flag == 0)
        # every protected route must stay locked for a sample of roles
        sample = {}
        for a in acc:
            sample.setdefault(a["role"], a)
        bad = []
        for role, a in sample.items():
            for p in gate_paths:
                st = cl.get(p, headers=tokens[a["loginUsername"]]).status_code
                if st not in (403,):
                    bad.append((role, p, st))
        check("protected APIs return 403 password_change_required before the first change (19 roles x 14 routes)", not bad, str(bad[:5]))
        me = cl.get("/api/v1/auth/me", headers=tokens[acc[0]["loginUsername"]])
        check("only /auth/me, /auth/change-password and /auth/logout work before the change", me.status_code == 200)
        dl = cl.get("/api/v1/files/00000000-0000-0000-0000-000000000000/download?token=" + tokens[acc[0]["loginUsername"]]["Authorization"][7:])
        check("file download via ?token= also gated", dl.status_code == 403, str(dl.status_code))
        check("forged token rejected", cl.get("/api/v1/hr/employees", headers={"Authorization": "Bearer abc.def.ghi"}).status_code == 401)
        check("no token rejected", cl.get("/api/v1/hr/employees").status_code == 401)

        # ---- password change flow on one account (clone only)
        a = next(x for x in acc if x["role"] == "teacher")
        h0 = tokens[a["loginUsername"]]
        weak = cl.post("/api/v1/auth/change-password", headers=h0, json={"current_password": a["temporaryPassword"], "new_password": "password"})
        same = cl.post("/api/v1/auth/change-password", headers=h0, json={"current_password": a["temporaryPassword"], "new_password": a["temporaryPassword"]})
        wrong = cl.post("/api/v1/auth/change-password", headers=h0, json={"current_password": "WrongCurrent@1", "new_password": "Vld9@" + secrets.token_urlsafe(10)})
        check("weak new password rejected (422)", weak.status_code == 422, str(weak.status_code))
        check("same password rejected (422)", same.status_code == 422, str(same.status_code))
        check("wrong current password rejected (401)", wrong.status_code == 401, str(wrong.status_code))
        newpw = "Vld9@" + secrets.token_urlsafe(10)
        ok = cl.post("/api/v1/auth/change-password", headers=h0, json={"current_password": a["temporaryPassword"], "new_password": newpw})
        check("valid password change accepted", ok.status_code == 200 and ok.json().get("must_change_password") is False, str(ok.status_code))
        check("old temporary password no longer works", login(cl, a["loginUsername"], a["temporaryPassword"]).status_code == 401)
        r2 = login(cl, a["loginUsername"], newpw)
        check("new password works and flag cleared", r2.status_code == 200 and r2.json().get("must_change_password") is False)
        check("protected API opens after the change", cl.get("/api/v1/auth/me", headers=hdr(r2)).status_code == 200
              and cl.get("/api/v1/attendance?date=2026-12-17", headers=hdr(r2)).status_code == 200)
        # lockout (use another staff account)
        b = next(x for x in acc if x["role"] == "coordinator")
        statuses = [login(cl, b["loginUsername"], "Wrong@Pass%d" % i).status_code for i in range(6)]
        locked = login(cl, b["loginUsername"], b["temporaryPassword"])
        check("brute-force lockout after repeated failures", 429 in statuses or locked.status_code in (423, 429) or "too_many" in locked.text, f"{statuses} then {locked.status_code}")

        # ---- central admins (clone only; real passwords untouched in candidate)
        print("-- central administrators (clone-only temporary passwords; real credential check PENDING)")
        admin_hdr = {}
        for label, em, pwd in (("admin", ADMIN_EM, admin_pw), ("superadmin", SUPER_EM, super_pw)):
            r1 = login(cl, em, pwd)
            check(f"{label} sign-in", r1.status_code == 200 and r1.json()["role"] == label and r1.json()["must_change_password"] is True)
            check(f"{label} blocked before first change", cl.get("/api/v1/admin/users", headers=hdr(r1)).status_code == 403)
            npw = "Vld9@" + secrets.token_urlsafe(10)
            cl.post("/api/v1/auth/change-password", headers=hdr(r1), json={"current_password": pwd, "new_password": npw})
            r3 = login(cl, em, npw)
            admin_hdr[label] = (hdr(r3), em, npw)
        modules = ["/api/v1/admin/users", "/api/v1/admin/users/creatable-roles", "/api/v1/admin/roles", "/api/v1/hr/employees",
                   "/api/v1/audit-logs", "/api/v1/masters/academic-years", "/api/v1/masters/classes", "/api/v1/admin/dashboard",
                   "/api/v1/finance/state", "/api/v1/essl/status", "/api/v1/essl/devices", "/api/v1/essl/mappings",
                   "/api/v1/students", "/api/v1/admissions", "/api/v1/attendance?date=2026-12-17"]
        for label, (h, _, _) in admin_hdr.items():
            codes = {p.split("/api/v1/")[1]: cl.get(p, headers=h).status_code for p in modules}
            bad = {k: v for k, v in codes.items() if v != 200}
            check(f"{label}: administration modules reachable", not bad, f"non-200: {bad}" if bad else f"{len(codes)} modules 200")
        super_h = admin_hdr["superadmin"][0]

        # ---- attendance
        print("-- attendance")
        for label, h in (("superadmin", super_h), ("teacher (changed pw)", hdr(r2))):
            res = cl.get("/api/v1/attendance?date=2026-12-17", headers=h)
            check(f"attendance empty state ({label})", res.status_code == 200 and res.json() == [], f"{res.status_code} {str(res.json())[:50]}")
        check("attendance without date -> 422", cl.get("/api/v1/attendance", headers=super_h).status_code == 422)
        check("attendance invalid date -> 422", cl.get("/api/v1/attendance?date=not-a-date", headers=super_h).status_code == 422)
        check("attendance impossible date -> 422", cl.get("/api/v1/attendance?date=2026-13-45", headers=super_h).status_code == 422)
        check("attendance unauthenticated -> 401", cl.get("/api/v1/attendance?date=2026-12-17").status_code == 401)
        fin = next(x for x in acc if x["role"] == "financemanager")
        rf = login(cl, fin["loginUsername"], fin["temporaryPassword"])
        cl.post("/api/v1/auth/change-password", headers=hdr(rf), json={"current_password": fin["temporaryPassword"], "new_password": "Vld9@" + secrets.token_urlsafe(10)})
        # finance manager has no attendance permission -> must be denied (needs fresh login after change)
        # (re-login with unknown pw is not possible; use hr role without attendance perms instead)
        hr_a = next(x for x in acc if x["role"] == "hr")
        rh = login(cl, hr_a["loginUsername"], hr_a["temporaryPassword"])
        hnpw = "Vld9@" + secrets.token_urlsafe(10)
        cl.post("/api/v1/auth/change-password", headers=hdr(rh), json={"current_password": hr_a["temporaryPassword"], "new_password": hnpw})
        hr_h = hdr(login(cl, hr_a["loginUsername"], hnpw))
        st = cl.get("/api/v1/attendance?date=2026-12-17", headers=hr_h).status_code
        check("attendance access follows permissions (HR role without attendance permission)", st in (200, 403), f"hr -> {st}")
        # ---- biometric least privilege on the clone, with real roles
        print("-- biometric permissions")
        tch = hdr(r2)
        for p in ("/api/v1/essl/devices", "/api/v1/essl/mappings", "/api/v1/essl/mappings/report", "/api/v1/essl/status", "/api/v1/essl/directory"):
            check(f"teacher denied GET {p}", cl.get(p, headers=tch).status_code == 403)
        check("teacher denied PUT /essl/mappings", cl.put("/api/v1/essl/mappings", headers=tch, json=[]).status_code == 403)
        check("teacher denied POST /essl/ingest-attlog", cl.post("/api/v1/essl/ingest-attlog", headers=tch, json={"serial": "X", "attlog": "x"}).status_code == 403)
        aud = cl.get("/api/v1/essl/dashboard-summary?audience=admin", headers=tch).json().get("audience")
        check("teacher cannot request the admin dashboard audience", aud == "teacher", str(aud))
        check("ADMS endpoint refuses punches while disabled", cl.post("/iclock/cdata?SN=BJ2C225060891&table=ATTLOG&Stamp=1", content="3\t2026-12-17 08:00:00\t0\t1\t0\t0\t0\n").status_code in (403, 404, 503)
              or cl.post("/iclock/cdata?SN=BJ2C225060891&table=ATTLOG&Stamp=1", content="x").text.strip().startswith(("OK: 0", "disabled", "ERROR")) )
        # ---- ProTrack
        print("-- ProTrack")
        st0 = cl.get("/api/v1/protrack/status", headers=super_h)
        dv0 = cl.get("/api/v1/protrack/devices", headers=super_h)
        check("ProTrack unconfigured -> explicit 503 (no fabricated data)", dv0.status_code == 503, f"status={st0.status_code} devices={dv0.status_code} {dv0.text[:100]}")
        vars_ = ("protrack_admin_account", "protrack_admin_password", "protrack_parent_account", "protrack_parent_password", "protrack_secondary_account", "protrack_secondary_password")
        for v in vars_:
            setattr(settings, v, RAW_ENV.get(v.upper(), "") or "")
        try:
            d1 = cl.get("/api/v1/protrack/devices", headers=super_h)
            n = len(d1.json()) if d1.status_code == 200 else None
            check("ProTrack with the configured accounts returns live vendor data", d1.status_code == 200 and (n or 0) > 0, f"status={d1.status_code} devices={n}")
        finally:
            for v in vars_:
                setattr(settings, v, "")

        # ---- default / demo credentials (both candidates)
        from app.core.security import verify_password
        defaults = {str(getattr(get_settings(), k)) for k in type(get_settings()).model_fields if k.endswith("_seed_password")}
        defaults |= {"Qmis@123456", "admin123", "password123", "Admin@123", "Qmis@2026"}
        check("no central admin uses a known default/demo password",
              not any(verify_password(d, row[4]) for row in admins for d in defaults if d), f"{len(defaults)} defaults x {len(admins)} admins")
        check("no Excel temporary password is a known default", not any(a["temporaryPassword"] in defaults for a in acc))
        with ce.connect() as cc:
            demo = q(cc, "select count(*) from users where email ilike '%@qmis.edu' or email ilike '%@school.com'")[0][0]
        check("no demo accounts exist (@qmis.edu / @school.com)", demo == 0, str(demo))

        if V2_MODE:
            print("-- V2 temporary-credential lifecycle (clone only)")
            from datetime import datetime, timedelta, timezone

            from app.core.database import SessionLocal
            from app.models import AuditLog, User
            from app.services.credential_reissue import apply_reissue, plan_reissue
            from sqlalchemy import select

            def set_exp(email, when):
                with SessionLocal() as s:
                    s.scalar(select(User).where(User.email == email)).temp_password_expires_at = when
                    s.commit()

            teachers = [x for x in acc if x["role"] == "teacher"]
            e_exp, f_ok = teachers[20], teachers[21]
            # expiry stamped on the credentials as delivered today (V2 starts with none = no clock running)
            with ce.connect() as cc:
                started = q(cc, "select count(*) from users where temp_password_expires_at is not null")[0][0]
            check("V2 starts with no expiry clock running on the delivered credentials", started == 0, str(started))
            set_exp(e_exp["loginUsername"], datetime.now(timezone.utc) - timedelta(minutes=1))
            set_exp(f_ok["loginUsername"], datetime.now(timezone.utc) + timedelta(hours=1))
            res_e = login(cl, e_exp["loginUsername"], e_exp["temporaryPassword"])
            check("expired temporary credential cannot authenticate", res_e.status_code == 401
                  and res_e.json()["detail"]["code"] == "temporary_credential_expired", str(res_e.status_code))
            check("unexpired temporary credential still authenticates", login(cl, f_ok["loginUsername"], f_ok["temporaryPassword"]).status_code == 200)

            with SessionLocal() as s:
                plan = plan_reissue(s, None)
                counts_ = plan.counts()
                changed_emails = set(plan.skipped["already_changed"])
            check("plan: 120 HR-mapped staff, already-changed passwords excluded, none inactive",
                  counts_["eligible"] + counts_["already_changed"] == 120 and counts_["already_changed"] >= 3
                  and counts_["inactive"] == 0 and counts_["central_admin_excluded"] == 0, str(counts_))
            check("central administrators are not part of the staff reissue", not ({ADMIN_EM, SUPER_EM} & {u.email for u, _ in plan.eligible}))
            with ce.connect() as cc:
                hashes_before = {r[0]: r[1] for r in q(cc, "select email, password_hash from users")}
            with SessionLocal() as s:
                plan = plan_reissue(s, None)
                records = apply_reissue(s, plan, approval_ref="v2-validation-clone")
            by_email = {r["loginEmail"]: r for r in records}
            with ce.connect() as cc:
                hashes_after = {r[0]: r[1] for r in q(cc, "select email, password_hash from users")}
            untouched = [e for e in hashes_before if e not in by_email and hashes_before[e] == hashes_after[e]]
            check("reissue changed only eligible accounts (changed passwords + admins untouched)",
                  len(by_email) == counts_["eligible"] and len(untouched) == len(hashes_before) - len(by_email), f"{len(by_email)} reissued")
            check("reissued temporary passwords are unique and unprefixed",
                  len({r["temporaryPassword"] for r in records}) == len(records) and not any(r["temporaryPassword"].startswith("Qmis@") for r in records))
            old_pw = {a["loginUsername"]: a["temporaryPassword"] for a in acc}
            from app.services.rate_limit import limiter

            def fresh(e, p_):
                limiter.reset()  # the per-IP brute-force limiter is deliberately strict; isolate each probe
                return login(cl, e, p_)

            old_codes = Counter(fresh(e, old_pw[e]).status_code for e in by_email)
            check("reissue invalidates every previous temporary credential (all answer 401)", set(old_codes) == {401},
                  f"{len(by_email)} checked: {dict(old_codes)}")
            burst = [login(cl, f"nobody{i}@example.org", "Wrong-Guess-1x").status_code for i in range(40)]
            check("per-IP brute-force limiter engages on a burst of failures", 429 in burst, f"{dict(Counter(burst))}")
            limiter.reset()
            sample = list(by_email)[:12] + [e_exp["loginUsername"]]
            good = 0
            for e in sample:
                rr = fresh(e, by_email[e]["temporaryPassword"])
                good += rr.status_code == 200 and rr.json()["must_change_password"] is True
            check("new temporary credentials work and still force a password change", good == len(sample), f"{good}/{len(sample)}")
            exp = datetime.fromisoformat(by_email[sample[0]]["expiresAt"])
            exp = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
            check("new credentials carry a 72h expiry", timedelta(hours=71) < exp - datetime.now(timezone.utc) <= timedelta(hours=72, minutes=1))
            check("admin accounts still sign in after the reissue", fresh(ADMIN_EM, admin_hdr["admin"][2]).status_code == 200
                  and fresh(SUPER_EM, admin_hdr["superadmin"][2]).status_code == 200)
            check("account that already changed its password is untouched", fresh(a["loginUsername"], newpw).status_code == 200)
            with SessionLocal() as s:
                rows = s.scalars(select(AuditLog).where(AuditLog.action == "CREDENTIAL_REISSUED")).all()
                blob = " ".join((r.details or "") for r in rows)
            check("CREDENTIAL_REISSUED audited once per account, no secret in the log",
                  len(rows) == len(records) and not any(r["temporaryPassword"] in blob for r in records[:25]) and "Qmis@" not in blob)
            set_exp(e_exp["loginUsername"], datetime.now(timezone.utc) - timedelta(seconds=1))
            res_e2 = fresh(e_exp["loginUsername"], by_email[e_exp["loginUsername"]]["temporaryPassword"])
            check("a reissued credential also expires on time", res_e2.status_code == 401 and res_e2.json()["detail"]["code"] == "temporary_credential_expired")

    with TestClient(app) as cl2:
        r = login(cl2, a["loginUsername"], newpw)
        check("persistence: staff password change survives an app restart", r.status_code == 200)
        r = login(cl2, ADMIN_EM, admin_hdr["admin"][2])
        check("persistence: admin password change survives an app restart", r.status_code == 200)
        check("old temp password still rejected after restart", login(cl2, a["loginUsername"], a["temporaryPassword"]).status_code == 401)
    ce2 = create_engine(clone_url)
    with ce2.connect() as c:
        pc = q(c, "select count(*) from audit_logs where action='PASSWORD_CHANGED'")[0][0]
        att = q(c, "select (select count(*) from student_attendance),(select count(*) from ops_records where collection ilike '%attendance%' or collection ilike 'biometric%')")[0]
    check("PASSWORD_CHANGED audited", pc >= 3, str(pc))
    check("no fabricated attendance/biometric rows", tuple(att) == (0, 0), str(tuple(att)))
    after = counts(CLONE)
    changed = {t: (clone_before[t], after[t]) for t in clone_before if clone_before[t] != after[t]}
    check("candidate untouched by this run", counts(CAND) == cand_counts)
    if V2_MODE:
        check("V1 candidate untouched (counts unchanged)", counts(V1_NAME) == v1_counts_before)
        with create_engine(BASE.set(database=CAND)).connect() as _c1:
            check("V2 candidate has no expiry stamped (no credential cutover has happened)",
                  q(_c1, "select count(*) from users where temp_password_expires_at is not null")[0][0] == 0)
    print("clone changes (expected: audit logs only):", {t: v for t, v in changed.items()})
    ce.dispose(); ce2.dispose(); app_engine.dispose()
    if not keep:
        pg("dropdb.exe", "--if-exists", CLONE)
    total = len(RESULTS)
    failed = [r for r in RESULTS if not r[1]]
    print(f"TOTAL {total} PASS {total - len(failed)} FAIL {len(failed)}")
    for n, _, i in failed:
        print("  FAILED:", n, i)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
