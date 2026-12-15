"""Static guards for production-readiness fixes (no JS test runner in repo)."""

from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"


def _read(relative: str) -> str:
    return (SRC / relative).read_text(encoding="utf-8")


def test_canteen_add_order_persists_before_success_modal():
    add_order = _read("Pages/CanteenManager/Orders/AddOrder.jsx")
    workspace = _read("Common/operations/CanteenOrderWorkspace.jsx")
    assert "CanteenOrderWorkspace" in add_order
    assert "API MISSING" in workspace
    assert "does not save an order" in workspace
    assert "setOrderModal(true)" not in add_order
    assert "await saveOrders(" not in add_order


def test_protrack_live_does_not_fall_back_to_first_device():
    source = _read("Common/Transport/useProtrackLive.js")
    assert "devicesList[0]" not in source
    assert "Never fall back to the first device" in source
    assert "byImei || byPlate || null" in source
    # Configured IMEI may still be polled even when not yet listed on /device/list.
    assert "chosen?.imei || wantImei" in source


def test_track_bus_map_labels_demo_as_not_live():
    map_source = _read("Pages/TransportManager/RouteData/Components/BusTrackingMap.jsx")
    assert "DEMO ROUTE — NOT LIVE GPS" in map_source
    assert "trackingMode" in map_source
    student = _read("Pages/Student/Transport/TrackBus.jsx")
    assert "live.devices[0]" not in student
    assert "trackingMode={hasLiveGps ? 'live' : 'demo'}" in student
