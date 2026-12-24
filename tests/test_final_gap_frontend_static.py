"""Static guards for the four remaining frontend gap closures."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"


def _read(rel: str) -> str:
    return (SRC / rel).read_text(encoding="utf-8")


def test_director_lms_uses_home_fun_backend():
    student = _read("Pages/Director/LMS/StudentLMS.jsx")
    teacher = _read("Pages/Director/LMS/TeacherLMS.jsx")
    helper = _read("Pages/Director/LMS/directorLmsData.js")
    view_student = _read("Pages/Director/LMS/ViewStudentLMS.jsx")
    view_teacher = _read("Pages/Director/LMS/ViewTeacherLMS.jsx")
    assert "HOMEWORK_LIST" not in student
    assert "TEACHER_LMS_LIST" not in teacher
    assert "hydrateDirectorLmsFromApi" in student
    assert "hydrateDirectorLmsFromApi" in teacher
    assert "hydrateHomeFunFromApi" in helper
    assert "hydrateHomeFunSubmissionsFromApi" in helper
    assert "MOCK_STUDENT" not in view_student
    assert "MOCK_TEACHER" not in view_teacher
    assert "Rahul Kumar Sharma" not in student
    assert "Anita Verma" not in teacher


def test_transport_expenses_do_not_bind_sample_fallback_rows():
    page = _read("Pages/TransportManager/TransportExpenses/TransportExpenses.jsx")
    data = _read("Pages/TransportManager/TransportExpenses/transportExpensesData.js")
    assert "hydrateTransportExpensesFromApi" in page
    assert "getFuelExpenses" in page
    assert "FUEL_EXPENSES.map" not in page
    assert "DEFAULT_FUEL_EXPENSES" not in data
    assert "FE-1001" not in data
    assert "getTransportRows(TRANSPORT_EXPENSES_STORAGE_KEY, [])" in data


def test_canteen_reports_export_loaded_server_rows():
    page = _read("Pages/CanteenManager/Reports/Reports.jsx")
    helper = _read("services/csvExport.js")
    assert "Export unavailable" not in page
    assert "downloadAuthorizedCsv" in page
    assert "downloadAuthorizedExcel" in page
    assert "visibleRows" in page
    assert "listOpsCollectionApi('canteen-orders')" in page
    assert "FORMULA_PREFIX" in helper
    assert "Order summary dataset unavailable" in page


def test_home_fun_unplaced_student_empty_state_keeps_access_copy():
    page = _read("Pages/Teacher/StudentDeliverables/HomeFun/HomeFun.jsx")
    backend = (ROOT / "backend/app/services/academics_collections.py").read_text(encoding="utf-8")
    assert "Class and section not allocated yet" in page
    assert "hasClassSectionAllocation" in page
    assert "Access stays limited until then." in page
    assert "rows missing either are not shown to families" in backend
