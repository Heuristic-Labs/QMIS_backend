"""Static checks that dedicated PRO portal wiring stays intact."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(*parts: str) -> str:
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_pro_role_home_path_and_demo_email():
    roles = _read("src", "constants", "roles.js")
    auth = _read("src", "context", "AuthContext.jsx")
    directory = _read("src", "Pages", "Authentication", "enterpriseUserDirectory.js")
    assert "PRO: { value: 'pro'" in roles
    assert "[ROLES.PRO]: '/pro/dashboard'" in roles
    assert "[ROLES.PRO]: '/pro/dashboard'" in auth
    assert "apiEmail: 'pro@qmis.edu'" in directory
    assert "role: ROLES.PRO" in directory
    assert "ENTERPRISE_USER_DIRECTORY" in auth
    assert "FAKE_CREDENTIALS" in auth
    assert "[ROLES.PRM]: '/front-office/dashboard'" in auth


def test_pro_app_layout_split_from_prm():
    app = _read("src", "App.jsx")
    assert "import('./Layout/ProLayout')" in app
    assert "ROLES.PRO" in app
    # Segment-aware guard — bare startsWith('/pro') falsely matches /process-auditor.
    assert 'pathname !== "/pro" && !pathname.startsWith("/pro/")' in app
    assert 'if (!pathname.startsWith("/pro")) {\n      return <Navigate to={ROLE_HOME_PATHS[ROLES.PRO]}' not in app
    # PRO must not share the PRM Front Office shell.
    assert "role === ROLES.PRM || role === ROLES.PRO" not in app
    assert "role === ROLES.PRM" in app


def test_pro_path_prefix_helper_avoids_process_auditor():
    helper = _read("src", "utils", "pathPrefix.js")
    assert "export const isPathUnder" in helper
    assert "path.startsWith(`${root}/`)" in helper
    assert "/process-auditor" in helper


def test_pro_sidebar_navigation_and_segment_match():
    sidebar = _read("src", "Common", "CommonSidebar", "CommonSidebar.jsx")
    assert "getNavigationForPath(location.pathname, activeRole)" in sidebar
    nav = _read("src", "Common", "navigation", "navigationRegistry.js")
    assert "prefix: '/pro'" in nav
    assert "proSidebarLinks" in nav
    resolver = _read("src", "Common", "CommonSidebar", "resolveSidebarLinks.js")
    assert "isPathUnder(pathname, '/pro')" in resolver
    assert resolver.index("'/process-auditor'") < resolver.index("isPathUnder(pathname, '/pro')")
    enquiry = _read(
        "src",
        "Pages",
        "Admin",
        "FrontOffice",
        "AdmissionEnquiry",
        "admissionEnquiryData.js",
    )
    assert "isPathUnder(pathname, '/pro')" in enquiry


def test_pro_sidebar_titles():
    sidebar = _read("src", "Common", "CommonSidebar", "Components", "sidebarLinks.js")
    for title in (
        "Dashboard",
        "Statutory Compliance Calendar",
        "Government Correspondence",
        "Affiliations & Recognitions",
        "Permits, NOCs & Licenses",
        "Regulatory Inspection Logs",
        "File Room Custody Linkages",
        "Finance Challan Verification",
        "Reports & Analytics",
    ):
        assert f'title: "{title}"' in sidebar
    assert 'to: "/pro/dashboard"' in sidebar
    assert 'to: "/pro/statutory-calendar"' in sidebar
    assert "export const proSidebarLinks" in sidebar
    assert "PRO: { value: proSidebarLinks" in sidebar


def test_pro_dashboard_and_portal_shell():
    dashboard = _read("src", "Pages", "PRO", "ProDashboard.jsx")
    assert "proService" in dashboard
    assert "if (statsRes.success)" in dashboard
    assert "Array.isArray(corrRes.data)" in dashboard
    assert "PRO Governance" in dashboard
    layout = _read("src", "Layout", "ProLayout.jsx")
    assert "createPortalLayout" in layout
    assert "roleKey: 'pro'" in layout
    assert "ProRoutes" in layout
    boundary = _read("src", "Pages", "PRO", "ProPortalErrorBoundary.jsx")
    assert "getDerivedStateFromError" in boundary
    assert "PRO portal error" in boundary
    admissions = _read("src", "services", "admissionsApi.js")
    assert "if (!Array.isArray(rows)) return []" in admissions


def test_pro_routes_compliance_pages_and_announcement_gate():
    routes = _read("src", "Routes", "ProRoutes.jsx")
    assert "ProComplianceCalendar" in routes
    assert "ProCorrespondence" in routes
    assert "ProPermits" in routes
    assert "ProFileRoomLinkages" in routes
    assert "EnterpriseOperationsRoutes" in routes
    assert "basePath: '/pro'" in routes
    assert "announcements.write" not in routes
    creators = _read("src", "Common", "Announcement", "announcementData.js")
    assert "export const CREATOR_ROLE_KEYS" in creators
    assert "ROLES.PRO" not in creators.split("CREATOR_ROLE_KEYS")[1].split("]")[0]
    assert "pro-gov-cases" in _read("src", "services", "campusCollectionRegistry.js")


def test_prm_and_prior_portals_still_present():
    app = _read("src", "App.jsx")
    assert 'import("./Layout/PRMLayout")' in app
    assert "import('./Layout/FileRoomLayout')" in app
    assert "import('./Layout/CctvLayout')" in app
    roles = _read("src", "constants", "roles.js")
    assert "FILE_ROOM: { value: 'fileroom'" in roles
    assert "CCTV: { value: 'cctv'" in roles