"""Generate academic fee installments from campus fee structures.

Mirrors the Account Head frontend ``applyFeeStructuresToStudents`` helper so enrollment
and Finance "Apply" write the same ledger shape.
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any

from app.services.academic_year_labels import academic_years_equivalent

DEFAULT_ACADEMIC_YEAR = "2026-2027"
DEFAULT_TUITION_AMOUNT = 36000
DEFAULT_FREQUENCY = "TERM_WISE"

_FREQUENCY_PLAN = {
    "ONE_TIME": {"count": 1, "labels": ["Full payment"], "month_offsets": [0]},
    "MONTHLY": {
        "count": 12,
        "labels": [f"Month {i + 1}" for i in range(12)],
        "month_offsets": list(range(12)),
    },
    "QUARTERLY": {
        "count": 4,
        "labels": ["Q1", "Q2", "Q3", "Q4"],
        "month_offsets": [0, 3, 6, 9],
    },
    "HALF_YEARLY": {
        "count": 2,
        "labels": ["Half 1", "Half 2"],
        "month_offsets": [0, 6],
    },
    "TERM_WISE": {
        "count": 3,
        "labels": ["Term 1", "Term 2", "Term 3"],
        "month_offsets": [0, 4, 8],
    },
    "CUSTOM_INSTALLMENT": {
        "count": 3,
        "labels": ["Installment 1", "Installment 2", "Installment 3"],
        "month_offsets": [0, 4, 8],
    },
}


def _class_key(value: Any) -> str:
    return str(value or "").strip().lower()


def _is_all_classes(value: Any) -> bool:
    text = _class_key(value)
    return text in {"", "all", "all classes", "all-classes", "*"}


def class_matches_structure(student_class: Any, structure_class: Any) -> bool:
    if _is_all_classes(structure_class):
        return True
    return _class_key(student_class) == _class_key(structure_class)


def years_match(left: Any, right: Any) -> bool:
    left_s = str(left or "").strip()
    right_s = str(right or "").strip()
    if not left_s or not right_s:
        return True
    eq = academic_years_equivalent(left_s, right_s)
    if eq is not None:
        return eq
    return left_s.lower() == right_s.lower()


def normalize_academic_year(value: Any) -> str:
    """Prefer canonical ``YYYY-YYYY`` so Finance filters match short labels like ``2026-27``."""
    text = str(value or "").strip()
    if not text:
        return DEFAULT_ACADEMIC_YEAR
    short = re.match(r"^(20\d{2})-(\d{2})$", text)
    if short:
        start = int(short.group(1))
        end_two = int(short.group(2))
        if end_two == (start + 1) % 100:
            return f"{start}-{start + 1}"
    return text


def _split_equal(total: float, parts: int) -> list[int]:
    rupees = max(0, int(round(float(total or 0))))
    if parts < 1:
        return [rupees]
    base = rupees // parts
    rem = rupees - base * parts
    return [base + (1 if i < rem else 0) for i in range(parts)]


def _parse_year_start(academic_year: str, start_date: str = "") -> tuple[int, int]:
    if start_date:
        try:
            parsed = date.fromisoformat(str(start_date)[:10])
            return parsed.year, parsed.month - 1
        except ValueError:
            pass
    match = re.search(r"(20\d{2})", str(academic_year or DEFAULT_ACADEMIC_YEAR))
    start_year = int(match.group(1)) if match else date.today().year
    return start_year, 5  # June


def _to_iso(year: int, month_index0: int, day: int) -> str:
    month = month_index0 + 1
    last = calendar.monthrange(year, month)[1]
    safe_day = min(max(int(day or 10), 1), last)
    return f"{year:04d}-{month:02d}-{safe_day:02d}"


def build_payment_schedule(
    *,
    amount: float,
    frequency: str = DEFAULT_FREQUENCY,
    academic_year: str = DEFAULT_ACADEMIC_YEAR,
    start_date: str = "",
    due_day_of_month: int = 10,
) -> dict:
    plan = _FREQUENCY_PLAN.get(str(frequency or "").upper()) or _FREQUENCY_PLAN["ONE_TIME"]
    amounts = _split_equal(amount, plan["count"])
    year, month0 = _parse_year_start(academic_year, start_date)
    parts = []
    for index, part_amount in enumerate(amounts):
        offset = plan["month_offsets"][index] if index < len(plan["month_offsets"]) else 0
        due_month = month0 + offset
        due_year = year + (due_month // 12)
        due_month_index = due_month % 12
        due_date = _to_iso(due_year, due_month_index, due_day_of_month)
        parts.append(
            {
                "index": index,
                "label": plan["labels"][index] if index < len(plan["labels"]) else f"Part {index + 1}",
                "amount": part_amount,
                "dueDate": due_date,
                "monthKey": due_date[:7],
            }
        )
    return {
        "frequency": str(frequency or "ONE_TIME").upper(),
        "totalAmount": max(0, int(round(float(amount or 0)))),
        "parts": parts,
    }


def schedule_to_installments(
    *,
    schedule: dict,
    student_id: str,
    academic_year: str,
    structure_id: str,
    fee_category_id: str | None,
    fee_head: str | None,
) -> list[dict]:
    head = fee_head or "Tuition Fee"
    rows = []
    for part in schedule.get("parts") or []:
        amount = float(part.get("amount") or 0)
        index = int(part.get("index") or 0)
        rows.append(
            {
                "id": f"INS-{structure_id}-{student_id}-{index + 1}",
                "studentId": student_id,
                "academicYear": academic_year,
                "feeStructureId": structure_id,
                "feeCategoryId": fee_category_id or "CAT-TUITION",
                "feeHead": head,
                "installmentLabel": f"{head} — {part.get('label') or f'Part {index + 1}'}",
                "month": part.get("monthKey") or "",
                "dueDate": part.get("dueDate") or "",
                "feeAmount": amount,
                "concessionAmount": 0,
                "fineAmount": 0,
                "netAmount": amount,
                "paidAmount": 0,
                "balanceAmount": amount,
                "status": "UNPAID",
                "fineWaived": False,
                "scheduleIndex": index,
                "frequency": schedule.get("frequency") or "ONE_TIME",
                "source": "fee-structure-apply",
            }
        )
    return rows


def _is_protected_installment(row: dict) -> bool:
    paid = float(row.get("paidAmount") or 0)
    return paid > 0 or str(row.get("status") or "").upper() in {"PAID", "PARTIALLY_PAID", "WAIVED"}


def _structure_amount(structure: dict) -> float:
    if structure.get("amount") is not None:
        return float(structure.get("amount") or 0)
    if structure.get("totalAmount") is not None:
        return float(structure.get("totalAmount") or 0)
    heads = structure.get("heads") or structure.get("feeHeads") or []
    if isinstance(heads, list) and heads:
        return float(sum(float(h.get("amount") or 0) for h in heads if isinstance(h, dict)))
    return 0.0


def _class_slug(class_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "", str(class_name or "").upper()) or "CLASS"
    return cleaned[:16]


def _year_slug(academic_year: str) -> str:
    key_match = re.search(r"(20\d{2})", str(academic_year or ""))
    start = key_match.group(1) if key_match else "AY"
    return f"{start[-2:]}{str(int(start) + 1)[-2:]}" if start.isdigit() else "AY"


def ensure_default_tuition_structures(
    *,
    students: list[dict],
    fee_structures: list[dict],
    fee_categories: list[dict],
    default_amount: float = DEFAULT_TUITION_AMOUNT,
) -> tuple[list[dict], list[dict]]:
    """Ensure CAT-TUITION exists and every enrolled class has an active tuition structure."""
    categories = list(fee_categories or [])
    if not any(str(c.get("id")) == "CAT-TUITION" for c in categories if isinstance(c, dict)):
        categories.insert(
            0,
            {"id": "CAT-TUITION", "name": "Tuition Fee", "code": "TUITION", "active": True},
        )

    structures = [row for row in (fee_structures or []) if isinstance(row, dict)]
    created: list[dict] = []

    for student in students or []:
        if not isinstance(student, dict):
            continue
        class_name = str(student.get("className") or "").strip()
        if not class_name:
            continue
        year = normalize_academic_year(student.get("academicYear") or DEFAULT_ACADEMIC_YEAR)
        has_match = any(
            class_matches_structure(class_name, row.get("className") or row.get("class") or row.get("classId"))
            and years_match(year, row.get("academicYear"))
            and str(row.get("status") or "ACTIVE").upper() != "INACTIVE"
            and _structure_amount(row) > 0
            for row in structures
        )
        if has_match:
            continue
        structure_id = f"FS-{_class_slug(class_name)}-TUITION-{_year_slug(year)}"
        if any(str(row.get("id")) == structure_id for row in structures):
            continue
        row = {
            "id": structure_id,
            "academicYear": year,
            "className": class_name,
            "feeCategoryId": "CAT-TUITION",
            "feeHead": "Tuition Fee",
            "frequency": DEFAULT_FREQUENCY,
            "amount": float(default_amount),
            "dueDayOfMonth": 10,
            "concessionApplicable": True,
            "mandatory": True,
            "status": "ACTIVE",
            "source": "auto-enroll-default",
        }
        structures.insert(0, row)
        created.append(row)

    return structures, categories


def _head_key(row: dict) -> str:
    category = str(row.get("feeCategoryId") or "").strip().upper()
    if category:
        return category
    return str(row.get("feeHead") or row.get("name") or "").strip().lower()


def _installment_logical_key(row: dict) -> str:
    student_id = str(row.get("studentId") or "")
    year = normalize_academic_year(row.get("academicYear") or "")
    part = row.get("scheduleIndex")
    if part is None:
        part = row.get("month") or row.get("dueDate") or ""
    return f"{student_id}|{_head_key(row)}|{year}|{part}"


def _structure_specificity(structure_class: Any) -> int:
    """Exact class beats All Classes when both would charge the same fee head."""
    return 0 if _is_all_classes(structure_class) else 1


def _pick_structures_for_student(student: dict, active_structures: list[dict]) -> list[dict]:
    """One structure per fee head/category — prefer class-specific over All Classes."""
    student_class = student.get("className")
    student_year = normalize_academic_year(student.get("academicYear") or "")
    chosen: dict[str, tuple[int, float, dict]] = {}
    for structure in active_structures:
        structure_class = structure.get("className") or structure.get("class") or structure.get("classId")
        if not class_matches_structure(student_class, structure_class):
            continue
        structure_year = str(structure.get("academicYear") or "").strip()
        if structure_year and student.get("academicYear") and not years_match(structure_year, student_year):
            continue
        key = _head_key(structure)
        if not key:
            continue
        specificity = _structure_specificity(structure_class)
        amount = _structure_amount(structure)
        prev = chosen.get(key)
        if prev is None or specificity > prev[0] or (specificity == prev[0] and amount > prev[1]):
            chosen[key] = (specificity, amount, structure)
    return [item[2] for item in chosen.values()]


def dedupe_unpaid_installments(installments: list[dict]) -> list[dict]:
    """Keep paid/partial rows; collapse duplicate unpaid rows for the same student/head/term."""
    protected: list[dict] = []
    unpaid_by_key: dict[str, dict] = {}
    for row in installments or []:
        if not isinstance(row, dict):
            continue
        if _is_protected_installment(row):
            protected.append(row)
            continue
        key = _installment_logical_key(row)
        existing = unpaid_by_key.get(key)
        if existing is None:
            unpaid_by_key[key] = row
            continue
        # Prefer the higher net amount if two unpaid clones exist.
        if float(row.get("netAmount") or row.get("feeAmount") or 0) > float(
            existing.get("netAmount") or existing.get("feeAmount") or 0
        ):
            unpaid_by_key[key] = row
    # Drop unpaid clones that collide with a protected row for the same logical term.
    protected_keys = {_installment_logical_key(row) for row in protected}
    unpaid = [row for key, row in unpaid_by_key.items() if key not in protected_keys]
    return [*unpaid, *protected]


ROUTE_FEE_SOURCES = {"transport-route-fee", "transport-enrollment"}


def is_route_billed_fee(structure: dict) -> bool:
    """Route transport fees are a tariff, not a bill.

    Only students enrolled on the route are charged, by the Transport Manager
    enrollment bridge. These structures are stored as "All Classes", so they
    must never be expanded onto every student here.
    """
    if str(structure.get("routeId") or "").strip():
        return True
    return str(structure.get("source") or "").strip() in ROUTE_FEE_SOURCES


def apply_fee_structures_to_students(
    *,
    students: list[dict],
    fee_structures: list[dict],
    existing_installments: list[dict],
    student_ids: set[str] | None = None,
) -> dict:
    target_students = [
        row
        for row in (students or [])
        if isinstance(row, dict)
        and row.get("id")
        and (student_ids is None or str(row.get("id")) in student_ids)
    ]
    active_structures = [
        row
        for row in (fee_structures or [])
        if isinstance(row, dict)
        and str(row.get("status") or "ACTIVE").upper() != "INACTIVE"
        and (row.get("className") or row.get("class") or row.get("classId"))
        and _structure_amount(row) > 0
        and not is_route_billed_fee(row)
    ]

    generated: list[dict] = []
    structure_ids_touched: set[str] = set()
    logical_keys_generated: set[str] = set()
    target_id_set = {str(row.get("id")) for row in target_students}

    for student in target_students:
        student_id = str(student.get("id"))
        selected = _pick_structures_for_student(student, active_structures)
        for structure in selected:
            structure_id = str(structure.get("id"))
            structure_ids_touched.add(structure_id)
            structure_year = str(structure.get("academicYear") or "").strip()
            year_label = normalize_academic_year(
                student.get("academicYear") or structure_year or DEFAULT_ACADEMIC_YEAR
            )
            schedule = structure.get("paymentSchedule")
            if not isinstance(schedule, dict) or not schedule.get("parts"):
                schedule = build_payment_schedule(
                    amount=_structure_amount(structure),
                    frequency=str(structure.get("frequency") or DEFAULT_FREQUENCY),
                    academic_year=year_label,
                    due_day_of_month=int(structure.get("dueDayOfMonth") or 10),
                )
            rows = schedule_to_installments(
                schedule=schedule,
                student_id=student_id,
                academic_year=year_label,
                structure_id=structure_id,
                fee_category_id=structure.get("feeCategoryId"),
                fee_head=structure.get("feeHead") or structure.get("name") or "Tuition Fee",
            )
            for row in rows:
                logical_keys_generated.add(_installment_logical_key(row))
            generated.extend(rows)

    keep = []
    for row in existing_installments or []:
        if not isinstance(row, dict):
            continue
        student_id = str(row.get("studentId") or "")
        if student_ids is not None and student_id not in target_id_set:
            keep.append(row)
            continue
        if _is_protected_installment(row):
            keep.append(row)
            continue
        # Replace unpaid clones for heads we just regenerated (even if structure ids differ).
        if _installment_logical_key(row) in logical_keys_generated:
            continue
        # Also drop unpaid rows from structures we touched (legacy path).
        if str(row.get("feeStructureId") or "") in structure_ids_touched:
            continue
        keep.append(row)

    protected_logical = {
        _installment_logical_key(row) for row in keep if _is_protected_installment(row)
    }
    fresh = [row for row in generated if _installment_logical_key(row) not in protected_logical]
    merged = dedupe_unpaid_installments([*fresh, *keep])

    return {
        "installments": merged,
        "generatedCount": len(fresh),
        "structuresApplied": len(structure_ids_touched),
        "studentsMatched": len({str(row.get("studentId")) for row in fresh}),
    }


def summarize_student_installments(installments: list[dict]) -> dict:
    total = 0.0
    paid = 0.0
    outstanding = 0.0
    for row in installments or []:
        if not isinstance(row, dict):
            continue
        fee = float(row.get("netAmount") if row.get("netAmount") is not None else row.get("feeAmount") or 0)
        paid_amt = float(row.get("paidAmount") or 0)
        bal = row.get("balanceAmount")
        balance = float(bal) if bal is not None else max(0.0, fee - paid_amt)
        status = str(row.get("status") or "").upper()
        if status == "WAIVED":
            continue
        total += fee
        paid += paid_amt
        outstanding += balance
    if outstanding <= 0 and paid > 0:
        fee_status = "Paid"
    elif outstanding > 0 and paid > 0:
        fee_status = "Partial"
    elif outstanding > 0:
        fee_status = "Pending"
    else:
        fee_status = "—"
    return {
        "feeTotal": round(total, 2),
        "feePaid": round(paid, 2),
        "feeOutstanding": round(outstanding, 2),
        "feeStatus": fee_status,
    }
