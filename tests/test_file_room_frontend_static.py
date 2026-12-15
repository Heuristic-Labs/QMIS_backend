"""Static checks that File Room portal wiring stays intact."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(*parts: str) -> str:
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_file_room_role_constant_and_home_path():
    roles = _read("src", "constants", "roles.js")
    auth = _read("src", "context", "AuthContext.jsx")
    directory = _read("src", "Pages", "Authentication", "enterpriseUserDirectory.js")
    assert "FILE_ROOM: { value: 'fileroom'" in roles
    assert "[ROLES.FILE_ROOM]: '/file-room/dashboard'" in roles
    assert "[ROLES.FILE_ROOM]: '/file-room/dashboard'" in auth
    assert "apiEmail: 'fileroom@qmis.edu'" in directory
    assert "role: ROLES.FILE_ROOM" in directory
    assert "ENTERPRISE_USER_DIRECTORY" in auth


def test_file_room_app_layout_guard():
    app = _read("src", "App.jsx")
    assert "import('./Layout/FileRoomLayout')" in app
    assert "ROLES.FILE_ROOM" in app
    assert 'pathname.startsWith("/file-room")' in app


def test_file_room_sidebar_titles():
    sidebar = _read("src", "Common", "CommonSidebar", "Components", "sidebarLinks.js")
    for title in (
        "Dashboard",
        "Document Repository & Register",
        "Physical Storage Mapping (Cupboard/Rack/Shelf)",
        "Issue & Return Checkout Registry",
        "Access Requisitions & Approvals",
        "Chain of Custody & Movement Logs",
        "Retention Rules & Archival Disposal",
        "Reports & Analytics",
    ):
        assert f'title: "{title}"' in sidebar
    assert 'to: "/file-room/dashboard"' in sidebar
    assert 'to: "/file-room/documents"' in sidebar
    assert "export const fileRoomSidebarLinks" in sidebar
    assert "FileRoom: { value: fileRoomSidebarLinks" in sidebar


def test_file_room_routes_custody_workflows():
    routes = _read("src", "Routes", "FileRoomRoutes.jsx")
    assert "FileRoomRepository" in routes
    assert "FileRoomStorageMapping" in routes
    assert "FileRoomCheckoutRegister" in routes
    assert "FileRoomAccessApprovals" in routes
    assert "FileRoomMovementLogs" in routes
    assert "FileRoomRetentionAudit" in routes
    assert "EnterpriseOperationsRoutes" in routes
    assert "basePath: '/file-room'" in routes
    layout = _read("src", "Layout", "FileRoomLayout.jsx")
    assert "createPortalLayout" in layout
    assert "roleKey: 'fileroom'" in layout