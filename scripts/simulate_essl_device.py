#!/usr/bin/env python3
"""Simulate an eSSL X990 ADMS device against the local QMIS ERP.

Does NOT re-point real machines. Safe for local ERP-side verification.

Usage (API must be running):
  python scripts/simulate_essl_device.py
  python scripts/simulate_essl_device.py --base-url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta

DEFAULT_BASE = "http://127.0.0.1:8000"
DEFAULT_SN = "BJ2C225060891"
TEST_PIN = "999999"
KNOWN_PIN = "81"  # documented sample staff PIN (Aravinda) — may be unmapped


def _req(method: str, url: str, data: bytes | None = None, timeout: float = 10.0) -> tuple[int, str]:
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "text/plain")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        return exc.code, body
    except urllib.error.URLError as exc:
        return 0, str(exc.reason if hasattr(exc, "reason") else exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate eSSL ADMS punches to QMIS")
    parser.add_argument("--base-url", default=DEFAULT_BASE)
    parser.add_argument("--sn", default=DEFAULT_SN)
    parser.add_argument("--pin", default=TEST_PIN, help="Synthetic unmapped PIN")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    sn = args.sn
    pin = args.pin
    results: list[dict] = []

    def step(name: str, ok: bool, detail: str) -> None:
        results.append({"step": name, "ok": ok, "detail": detail})
        mark = "PASS" if ok else "FAIL"
        print(f"[{mark}] {name}: {detail}")

    # 1. Registration / options
    code, body = _req(
        "GET",
        f"{base}/iclock/cdata?SN={sn}&options=all&pushver=2.4.1",
    )
    step(
        "device_registration",
        code == 200 and f"GET OPTION FROM: {sn}" in body and "Realtime=1" in body,
        f"HTTP {code}; {body.splitlines()[0] if body else ''}",
    )

    # 2. Heartbeat
    code, body = _req("GET", f"{base}/iclock/getrequest?SN={sn}")
    step("heartbeat", code == 200 and body.strip() == "OK", f"HTTP {code}; {body.strip()!r}")

    now = datetime.now().replace(microsecond=0)
    cin = (now - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
    cout = (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")

    # 3. Check-in
    att_in = f"{pin}\t{cin}\t0\t1\t0\t0\n"
    code, body = _req("POST", f"{base}/iclock/cdata?SN={sn}&table=ATTLOG&Stamp=9999", att_in.encode())
    step("check_in", code == 200 and body.strip().startswith("OK:"), f"HTTP {code}; {body.strip()!r}")

    # 4. Check-out
    att_out = f"{pin}\t{cout}\t1\t1\t0\t0\n"
    code, body = _req("POST", f"{base}/iclock/cdata?SN={sn}&table=ATTLOG&Stamp=9999", att_out.encode())
    step("check_out", code == 200 and body.strip().startswith("OK:"), f"HTTP {code}; {body.strip()!r}")

    # 5. Duplicate check-in (same second)
    code, body = _req("POST", f"{base}/iclock/cdata?SN={sn}&table=ATTLOG&Stamp=9999", att_in.encode())
    step(
        "duplicate_punch",
        code == 200 and body.strip() == "OK: 1",
        f"HTTP {code}; device ack {body.strip()!r} (server should store 0 new raw rows)",
    )

    # 6. Unmapped PIN (explicit second synthetic)
    unmapped_pin = "888888"
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    att_u = f"{unmapped_pin}\t{stamp}\t0\t1\t0\t0\n"
    code, body = _req("POST", f"{base}/iclock/cdata?SN={sn}&table=ATTLOG&Stamp=9999", att_u.encode())
    step("unmapped_pin", code == 200 and body.strip().startswith("OK:"), f"HTTP {code}; {body.strip()!r}")

    # 7. Invalid request (bad line + unknown SN)
    code, body = _req(
        "POST",
        f"{base}/iclock/cdata?SN={sn}&table=ATTLOG&Stamp=9999",
        b"not-a-valid-attlog-line\n",
    )
    step("invalid_attlog_line", code == 200 and body.strip() == "OK: 0", f"HTTP {code}; {body.strip()!r}")

    code, body = _req(
        "POST",
        f"{base}/iclock/cdata?SN=UNKNOWNDEVICE999&table=ATTLOG&Stamp=9999",
        f"{KNOWN_PIN}\t{stamp}\t0\t1\t0\t0\n".encode(),
    )
    step("unknown_serial", code == 403 and not body.strip().startswith("OK"), f"HTTP {code}; {body.strip()!r}")

    # 8. Documented sample staff PIN (may remain pending-mapping)
    sample = (
        f"{KNOWN_PIN}\t{cin}\t0\t1\t0\t0\n"
        f"{KNOWN_PIN}\t{cout}\t1\t1\t0\t0\n"
    )
    code, body = _req("POST", f"{base}/iclock/cdata?SN={sn}&table=ATTLOG&Stamp=9999", sample.encode())
    step("sample_staff_pin_81", code == 200 and "OK: 2" in body.strip(), f"HTTP {code}; {body.strip()!r}")

    failed = [r for r in results if not r["ok"]]
    print("\nSummary:", json.dumps({"passed": len(results) - len(failed), "failed": len(failed), "steps": results}, indent=2))
    print("\nNOTE: These are SIMULATED punches, not real device punches.")
    print("Live machine connectivity remains pending until a physical device posts ATTLOG.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
