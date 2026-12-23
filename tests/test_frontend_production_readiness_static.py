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
    assert "Never falls back to an arbitrary device" in source
    assert "getMyBusTrackApi" in source
    assert "imeis:" not in source


def test_track_bus_pages_use_authorized_live_gps():
    student = _read("Pages/Student/Transport/TrackBus.jsx")
    manager = _read("Pages/TransportManager/RouteData/TrackBus.jsx")
    route_data = _read("Pages/TransportManager/RouteData/RouteData.jsx")
    driver = _read("Pages/Driver/Dashboard/Dashboard.jsx")
    live_map = _read("Common/Transport/LiveBusMap.jsx")
    assert "hasLiveGps = false" not in student
    assert "useProtrackLive" in student
    assert "LiveBusMap" in student
    assert "TRACKING_PRESETS" not in manager
    assert "LiveBusMap" in manager
    assert "DEMO ROUTE — NOT LIVE GPS" not in route_data
    assert "useProtrackLive" in driver
    assert "ETA unavailable" in live_map
    assert "32 km/h" not in live_map
    assert "ROUTE_COORDS" not in live_map
