"""Event → WhatsApp content + AskEva template mapping.

AskEva free-form text only works inside an open chat session. Cold outreach needs a
Meta-approved template. Event templates are configured in .env; message bodies always
carry the correct business content for open sessions / future variable templates.
"""

from __future__ import annotations

from app.core.config import settings
from app.services.integrations import templates as tpl

# Logical events used by admissions / finance / exams / reminders.
EVENT_ENQUIRY = "enquiry"
EVENT_ADMISSION = "admission"
EVENT_ENROLLMENT = "enrollment"
EVENT_FEE_RECEIPT = "fee_receipt"
EVENT_FEE_DUE = "fee_due"
EVENT_PAYMENT_LINK = "payment_link"
EVENT_RESULT = "result"
EVENT_GENERIC = "generic"
EVENT_GATEPASS_OUT = "gatepass_out"
EVENT_GATEPASS_IN = "gatepass_in"
EVENT_APPOINTMENT = "appointment"
EVENT_OTP = "otp"
EVENT_PARENT_ID_CARD = "parent_id_card"
EVENT_STATUS_UPDATE = "status_update"


def template_for_event(event: str | None) -> str:
    """Approved AskEva template name for this event (empty = text-only / session required)."""
    key = str(event or EVENT_GENERIC).strip().lower()
    mapping = {
        EVENT_ENQUIRY: settings.whatsapp_template_enquiry,
        EVENT_ADMISSION: settings.whatsapp_template_admission,
        EVENT_ENROLLMENT: settings.whatsapp_template_enrollment,
        EVENT_FEE_RECEIPT: settings.whatsapp_template_fee_receipt,
        EVENT_FEE_DUE: settings.whatsapp_template_fee_due,
        EVENT_PAYMENT_LINK: settings.whatsapp_template_payment_link,
        EVENT_RESULT: settings.whatsapp_template_result,
        EVENT_GENERIC: settings.whatsapp_template_name,
        EVENT_GATEPASS_OUT: settings.whatsapp_template_gatepass_out,
        EVENT_GATEPASS_IN: settings.whatsapp_template_gatepass_in,
        EVENT_APPOINTMENT: settings.whatsapp_template_appointment,
        EVENT_OTP: settings.whatsapp_template_otp,
        EVENT_PARENT_ID_CARD: settings.whatsapp_template_parent_id_card,
        EVENT_STATUS_UPDATE: settings.whatsapp_template_status_update,
    }
    named = str(mapping.get(key) or "").strip()
    if named:
        return named
    # Welcome-style templates are OK for admissions funnel only — never for fees/results.
    if key in {EVENT_ENQUIRY, EVENT_ADMISSION, EVENT_ENROLLMENT, EVENT_GENERIC}:
        return str(settings.whatsapp_template_name or "").strip()
    return ""


def fee_receipt_message(*, student_name: str, receipt_no: str, amount_label: str) -> tuple[str, list[str]]:
    school = settings.school_display_name
    text = tpl.fee_receipt_whatsapp(
        school_name=school,
        receipt_no=receipt_no,
        amount_label=amount_label,
        student_name=student_name,
    )
    # Matches AskEva fee_payment_done:
    # Hello {{1}}, payment of {{2}} received for {{3}}. Receipt no. {{4}}.
    name = student_name or "Parent"
    return text, [name, amount_label, name, str(receipt_no)]


def fee_due_message(
    *,
    student_name: str,
    label: str,
    amount_label: str,
    due_label: str,
) -> tuple[str, list[str]]:
    school = settings.school_display_name
    text = tpl.fee_due_whatsapp(
        school_name=school,
        student_name=student_name,
        label=label,
        amount_label=amount_label,
        due_label=due_label,
    )
    return text, [student_name or "Parent", label, amount_label, due_label]


def payment_link_message(
    *,
    student_name: str,
    amount_label: str,
    reference: str,
    url: str,
) -> tuple[str, list[str]]:
    school = settings.school_display_name
    text = tpl.payment_link_whatsapp(
        school_name=school,
        student_name=student_name,
        amount_label=amount_label,
        reference=reference,
        url=url,
    )
    return text, [student_name or "Parent", amount_label, reference, url]


def result_message(*, student_name: str, exam_name: str, subject: str) -> tuple[str, list[str]]:
    school = settings.school_display_name
    text = tpl.result_publish_whatsapp(
        school_name=school,
        student_name=student_name,
        exam_name=exam_name,
        subject=subject,
    )
    return text, [student_name or "Parent", exam_name, subject]


def enquiry_message(*, student_name: str, class_name: str, enquiry_code: str) -> tuple[str, list[str]]:
    school = settings.school_display_name
    text = tpl.enquiry_ack_whatsapp(
        school_name=school,
        student_name=student_name,
        class_name=class_name,
        enquiry_code=enquiry_code,
    )
    return text, [student_name or "Parent", class_name, enquiry_code]


def admission_message(*, student_name: str, class_name: str, admission_code: str) -> tuple[str, list[str]]:
    school = settings.school_display_name
    text = tpl.admission_ack_whatsapp(
        school_name=school,
        student_name=student_name,
        class_name=class_name,
        admission_code=admission_code,
    )
    return text, [student_name or "Parent", class_name, admission_code]


def enrollment_message(*, student_name: str, class_name: str, admission_code: str) -> tuple[str, list[str]]:
    school = settings.school_display_name
    text = tpl.enrollment_ack_whatsapp(
        school_name=school,
        student_name=student_name,
        class_name=class_name,
        admission_code=admission_code,
    )
    return text, [student_name or "Parent", class_name, admission_code]


# ---------------------------------------------------------------------------
# Other approved AskEva templates (built now, called by features later).
# Each builder returns {"text", "params", "extras", "force_template", "event"}; pass them to
# notify.send_whatsapp(to_phone=..., text=..., event=..., template_params=..., template_extras=...,
# force_template=...). Variable order matches the approved templates in the AskEva account.
# Templates with a media header or URL button cannot be sent as free text -> force_template=True.
# ---------------------------------------------------------------------------


def _clean(value: object, fallback: str = "-") -> str:
    text = str(value if value is not None else "").strip()
    return text or fallback


def gatepass_out_message(
    *,
    visitor_name: str,
    pass_no: str,
    designation: str,
    persons: object,
    date_label: str,
    in_time: str,
    out_time: str,
    purpose: str,
) -> dict:
    """AskEva `gatepass_out` (8 variables)."""
    params = [
        _clean(visitor_name, "Visitor"),
        _clean(pass_no),
        _clean(designation),
        _clean(persons, "1"),
        _clean(date_label),
        _clean(in_time),
        _clean(out_time),
        _clean(purpose),
    ]
    text = (
        f"*Gate Pass - Exit*\nHi {params[0]},\nPass No: {params[1]}\nDesignation: {params[2]}\n"
        f"No. of Persons: {params[3]}\nDate: {params[4]}\nIn Time: {params[5]}\nOut Time: {params[6]}\n"
        f"Purpose of Visit: {params[7]}\nThank you!\n{settings.school_display_name}"
    )
    return {"text": text, "params": params, "extras": None, "force_template": False, "event": EVENT_GATEPASS_OUT}


def gatepass_in_message(
    *,
    visitor_name: str,
    pass_no: str,
    designation: str,
    persons: object,
    date_label: str,
    in_time: str,
    purpose: str,
) -> dict:
    """AskEva `gatepass_in` (7 variables)."""
    params = [
        _clean(visitor_name, "Visitor"),
        _clean(pass_no),
        _clean(designation),
        _clean(persons, "1"),
        _clean(date_label),
        _clean(in_time),
        _clean(purpose),
    ]
    text = (
        f"*Gate Pass - Entry*\nHi {params[0]},\nPass No: {params[1]}\nDesignation: {params[2]}\n"
        f"No. of Persons: {params[3]}\nDate: {params[4]}\nIn Time: {params[5]}\n"
        f"Purpose of Visit: {params[6]}\nThank you!\n{settings.school_display_name}"
    )
    return {"text": text, "params": params, "extras": None, "force_template": False, "event": EVENT_GATEPASS_IN}


def appointment_message(*, visitor_name: str, qr_document_url: str, filename: str = "visitor-pass.pdf") -> dict:
    """AskEva `school_appointment`: QR document header + {{name}}. Template send only."""
    name = _clean(visitor_name, "Visitor")
    text = (
        f"Hi {name}, your appointment is confirmed! Please show the attached QR code to the security "
        f"personnel at the school entrance for a hassle-free entry. Thank you! {settings.school_display_name}"
    )
    extras = {
        "header": {"type": "document", "link": str(qr_document_url or "").strip(), "filename": filename},
        "body_param_names": ["name"],
    }
    return {"text": text, "params": [name], "extras": extras, "force_template": True, "event": EVENT_APPOINTMENT}


def otp_message(*, code: str) -> dict:
    """AskEva `login_otp` (AUTHENTICATION): {{1}} = code, and the code again for the copy-code button."""
    value = _clean(code, "")
    text = f"{value} is your verification code. For your security, do not share this code."
    extras = {"button_url_params": [value]}
    return {"text": text, "params": [value], "extras": extras, "force_template": True, "event": EVENT_OTP}


def parent_id_card_message(*, parent_name: str, image_url: str) -> dict:
    """AskEva `parent_id_card_reference`: image header + {{Name}}. Template send only."""
    name = _clean(parent_name, "Parent")
    text = f"Hello {name}\nPlease find the attached Parent ID Card for your reference."
    extras = {
        "header": {"type": "image", "link": str(image_url or "").strip()},
        "body_param_names": ["Name"],
    }
    return {"text": text, "params": [name], "extras": extras, "force_template": True, "event": EVENT_PARENT_ID_CARD}


def status_update_message(*, video_url: str) -> dict:
    """AskEva `statusapr5` (MARKETING): video header, no body variables. Send only to opted-in contacts."""
    text = "A Voice Worth Hearing"
    extras = {"header": {"type": "video", "link": str(video_url or "").strip()}}
    return {"text": text, "params": [], "extras": extras, "force_template": True, "event": EVENT_STATUS_UPDATE}
