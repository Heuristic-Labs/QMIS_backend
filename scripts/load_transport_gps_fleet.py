"""Load school bus vehicles + routes with their ProTrack365 GPS IMEIs into the ops records.

Idempotent: records are matched by public id (VEH-ROUTE<n>, RT-ROUTE<n>); existing records keep any
fields staff have edited (driver, fees, stops...) and only get the plate / IMEI / names filled in.

Usage (from backend/):
    python -m scripts.load_transport_gps_fleet                 # dry run, prints what would change
    python -m scripts.load_transport_gps_fleet --apply         # write to the DATABASE_URL database
    python -m scripts.load_transport_gps_fleet --apply --i-understand-live   # needed for a non-local database

Route 11 uses the client-provided plate and IMEI. If the vendor still cannot
see that IMEI, the ERP mapping stays in place and tracking reports
vendor_unavailable. Another bus is never substituted.
"""

from __future__ import annotations

import argparse
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.core.config import settings
from app.core.database import SessionLocal
from app.models import Campus, OpsRecord

# route number -> (vehicle plate as given by the school, ProTrack365 IMEI)
FLEET: dict[int, tuple[str, str]] = {
    1: ("TN58BB3769", "355710090439063"),
    2: ("TN58BK3276", "355710090241659"),
    3: ("TN58BK3209", "355710090480810"),
    4: ("TN58BK4225", "355710090504106"),
    5: ("TN58BK4245", "355710090459319"),
    6: ("TN58AE4654", "355710090054235"),
    7: ("TN58AL8503", "355710090039731"),
    8: ("TN58AR4456", "355710090482493"),
    9: ("TN58AE4730", "355710090482956"),
    10: ("TN58AE4642", "355710090504122"),
    11: ("TN58BL4028", "355710090438966"),
    12: ("TN58AL8510", "355710090498671"),
    13: ("TN58AD3578", "355710090487369"),
}

END_LOCATION = "Queen Mira International School"


def _vehicle_body(n: int, plate: str, imei: str) -> dict:
    return {
        "id": f"VEH-ROUTE{n}",
        "vehicleNumber": plate,
        "category": "Bus",
        "gpsImei": imei,
        "imei": imei,
    }


def _route_body(n: int, plate: str, imei: str) -> dict:
    return {
        "id": f"RT-ROUTE{n}",
        "routeName": f"Route {n}",
        "startLocation": "Pickup",
        "endLocation": END_LOCATION,
        "vehicleId": f"VEH-ROUTE{n}",
        "vehicleNumber": plate,
        "gpsImei": imei,
        "imei": imei,
        "stops": [],
        "totalStops": 0,
    }


def _upsert(db, campus_id, collection: str, desired: dict, apply: bool) -> str:
    public_id = desired["id"]
    row = db.scalar(
        select(OpsRecord).where(
            OpsRecord.campus_id == campus_id,
            OpsRecord.collection == collection,
            OpsRecord.public_id == public_id,
        )
    )
    now = datetime.now(timezone.utc)
    if row is None:
        if apply:
            db.add(
                OpsRecord(
                    id=uuid.uuid4(),
                    campus_id=campus_id,
                    collection=collection,
                    public_id=public_id,
                    body=desired,
                    updated_at=now,
                )
            )
        return "create"
    body = dict(row.body or {})
    changed = False
    for key in ("vehicleNumber", "gpsImei", "imei", "vehicleId", "routeName", "category"):
        if key in desired and body.get(key) != desired[key]:
            body[key] = desired[key]
            changed = True
    for key, value in desired.items():
        if key not in body:
            body[key] = value
            changed = True
    if not changed:
        return "unchanged"
    if apply:
        row.body = body
        row.updated_at = now
    return "update"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--apply", action="store_true", help="write changes (default is a dry run)")
    parser.add_argument("--i-understand-live", action="store_true", help="allow a non-local database")
    args = parser.parse_args()

    url = make_url(settings.database_url)
    local = (url.host or "") in {"localhost", "127.0.0.1", ""}
    print(f"Target database: {url.host or 'sqlite'} / {url.database}  ({'local' if local else 'REMOTE'})")
    if args.apply and not local and not args.i_understand_live:
        raise SystemExit("Refusing to write to a non-local database without --i-understand-live")

    db = SessionLocal()
    try:
        campus = db.scalar(select(Campus).where(Campus.code == "QMIS-MDU")) or db.scalar(select(Campus))
        if campus is None:
            raise SystemExit("No campus found in this database.")
        print(f"Campus: {campus.code}")
        counts: dict[str, int] = {}
        for n, (plate, imei) in sorted(FLEET.items()):
            for collection, body in (
                ("transport-vehicles", _vehicle_body(n, plate, imei)),
                ("transport-routes", _route_body(n, plate, imei)),
            ):
                result = _upsert(db, campus.id, collection, body, args.apply)
                counts[result] = counts.get(result, 0) + 1
                print(f"  Route {n:>2} {collection:<18} {body['id']:<14} {plate} {imei}  -> {result}")
        if args.apply:
            db.commit()
            print("Applied:", counts)
        else:
            db.rollback()
            print("Dry run (nothing written):", counts)
    finally:
        db.close()


if __name__ == "__main__":
    main()
