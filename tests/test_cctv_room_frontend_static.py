"""Static checks that CCTV portal wiring stays intact."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(*parts: str) -> str:
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_cctv_role_constant_and_home_path():
    roles = _read("src", "constants", "roles.js")
    auth = _read("src", "context", "AuthContext.jsx")
    directory = _read("src", "Pages", "Authentication", "enterpriseUserDirectory.js")
    assert "CCTV: { value: 'cctv'" in roles
    assert "[ROLES.CCTV]: '/cctv/dashboard'" in roles
    assert "[ROLES.CCTV]: '/cctv/dashboard'" in auth
    assert "apiEmail: 'cctv@qmis.edu'" in directory
    assert "role: ROLES.CCTV" in directory
    assert "ENTERPRISE_USER_DIRECTORY" in auth


def test_cctv_app_layout_guard():
    app = _read("src", "App.jsx")
    assert "import('./Layout/CctvLayout')" in app
    assert "ROLES.CCTV" in app
    assert 'pathname === "/cctv" || pathname.startsWith("/cctv/")' in app


def test_cctv_sidebar_titles():
    sidebar = _read("src", "Common", "CommonSidebar", "Components", "sidebarLinks.js")
    for title in (
        "Dashboard",
        "Camera Inventory & Physical Locations",
        "Daily Operational Status Monitoring",
        "Footage Requisitions & Approval Workflows",
        "Incident Marked Footage Vault",
        "Footage Delivery & Download Access Logs",
        "Retention Policies & Purge Logs",
        "Reports & Analytics",
    ):
        assert f'title: "{title}"' in sidebar
    assert 'to: "/cctv/dashboard"' in sidebar
    assert 'to: "/cctv/footage-requests"' in sidebar
    assert "export const cctvSidebarLinks" in sidebar
    assert "CCTV: { value: cctvSidebarLinks" in sidebar


def test_cctv_routes_surveillance_workflows():
    routes = _read("src", "Routes", "CctvRoutes.jsx")
    assert "CctvCameraInventory" in routes
    assert "CctvFootageRequests" in routes
    assert "CctvOperationalStatus" in routes
    assert "CctvIncidentVault" in routes
    assert "EnterpriseOperationsRoutes" in routes
    assert "basePath: '/cctv'" in routes
    layout = _read("src", "Layout", "CctvLayout.jsx")
    assert "createPortalLayout" in layout
    assert "CctvRoutes" in layout


def test_file_room_portal_still_present():
    """Phase 3 must not remove Phase 2 File Room wiring."""
    roles = _read("src", "constants", "roles.js")
    assert "FILE_ROOM: { value: 'fileroom'" in roles
    assert "import('./Layout/FileRoomLayout')" in _read("src", "App.jsx")