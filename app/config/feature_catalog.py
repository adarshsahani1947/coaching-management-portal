"""
AS Institute Portal — Granular Feature Flag & System Policy Catalog
(`app/config/feature_catalog.py`)

Defines all administrator-configurable, database-backed, audited feature flags
and operational policies. Security-critical protections (CSRF, RBAC, password
hashing, session rotation, audit logging, CSP) are deliberately NOT exposed as
ordinary disableable flags.
"""

from __future__ import annotations

from typing import Any, Dict, List

ALL_ROLES = ["admin", "teacher", "student", "developer"]

FEATURE_FLAG_CATALOG: List[Dict[str, Any]] = [
    # Access & Registration
    {"key": "public_registration", "title": "Public Registration", "category": "Access & Admissions", "description": "Master toggle allowing public self-registration pages.", "default_enabled": True, "allowed_roles": ["student", "teacher"], "legacy_key": "module_admissions"},
    {"key": "student_registration", "title": "Student Self-Registration", "category": "Access & Admissions", "description": "Allow prospective students to submit online admission applications.", "default_enabled": True, "allowed_roles": ["student"], "legacy_key": "student_registration_open"},
    {"key": "teacher_registration", "title": "Faculty Self-Registration", "category": "Access & Admissions", "description": "Allow teachers to apply online for faculty onboarding.", "default_enabled": True, "allowed_roles": ["teacher"], "legacy_key": "teacher_registration_open"},
    {"key": "manual_admission", "title": "Manual Admission Entry", "category": "Access & Admissions", "description": "Allow admins and authorized teachers to admit students directly.", "default_enabled": True, "allowed_roles": ["admin", "teacher"]},
    {"key": "profile_editing", "title": "Profile Editing Requests", "category": "Portals", "description": "Allow users to submit profile update requests.", "default_enabled": True, "allowed_roles": ["student", "teacher", "admin"]},
    # AI Assistant
    {"key": "ai_assistant", "title": "Client-Side AI Assistant", "category": "AI & Study", "description": "Enable the local browser-based floating AI study assistant widget.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    {"key": "ai_math_solver", "title": "Step-by-Step Math Solver", "category": "AI & Study", "description": "Enable the safe local symbolic/numeric mathematics solver inside the assistant.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    {"key": "ai_educational_assistance", "title": "AI Educational Tutoring", "category": "AI & Study", "description": "Allow local WebGPU model explanations, hints, and practice question drafting.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    # Examinations & Practice
    {"key": "practice_tests", "title": "Practice Mock Tests", "category": "Examinations", "description": "Allow students to attempt unproctored practice tests and retry incorrect questions.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    {"key": "live_examinations", "title": "Live Examinations & CBT", "category": "Examinations", "description": "Enable scheduled/live CBT examinations, guest exam access, offline exams, admit cards, and grading.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"], "legacy_key": "module_exams"},
    {"key": "guest_exam_access", "title": "Guest Examination Entry", "category": "Examinations", "description": "Allow verified students to attempt eligible CBT examinations via admission number and DOB without full login.", "default_enabled": True, "allowed_roles": ["student", "admin"]},
    {"key": "exam_ai_in_practice", "title": "Allow AI in Practice Tests", "category": "Examinations", "description": "Explicitly permit assistant hints during designated practice tests only (active live exams always block AI).", "default_enabled": False, "allowed_roles": ["student"]},
    # Finance & Payments
    {"key": "online_payments", "title": "Online Fee Payments", "category": "Finance", "description": "Enable online payment tracking/mode selection in fee collection workflows.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"], "legacy_key": "module_fees"},
    {"key": "cash_payments", "title": "Cash Fee Payments", "category": "Finance", "description": "Allow cash fee collection and receipt issuance at the institute counter.", "default_enabled": True, "allowed_roles": ["admin", "teacher"]},
    # Attendance
    {"key": "qr_attendance", "title": "QR Attendance & Exam Scanner", "category": "Attendance", "description": "Enable exam-day and campus QR scanning for instant attendance check-in.", "default_enabled": True, "allowed_roles": ["admin", "teacher"], "legacy_key": "module_qr_scan"},
    {"key": "manual_attendance", "title": "Manual Attendance Registers", "category": "Attendance", "description": "Enable manual daily student and faculty attendance registers.", "default_enabled": True, "allowed_roles": ["admin", "teacher"], "legacy_key": "module_attendance"},
    {"key": "teacher_attendance", "title": "Faculty Attendance & Payouts", "category": "Attendance", "description": "Enable faculty attendance registers and salary payout tracking.", "default_enabled": True, "allowed_roles": ["admin", "teacher"], "legacy_key": "module_teacher_attendance"},
    # Operations
    {"key": "transport", "title": "Bus & Transport Routes", "category": "Operations", "description": "Enable bus routes, driver details, and student transport assignments.", "default_enabled": True, "allowed_roles": ["admin", "student"], "legacy_key": "module_transport"},
    # Communications
    {"key": "notifications", "title": "Notices & Announcements", "category": "Communication", "description": "Enable institute announcements and email/SMS notification alerts.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"], "legacy_key": "module_announcements"},
    {"key": "student_messaging", "title": "Student Notices & Messaging", "category": "Communication", "description": "Allow student-targeted notices and communication updates.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    {"key": "teacher_messaging", "title": "Teacher Messaging & Alerts", "category": "Communication", "description": "Allow authorized teachers to broadcast notices to assigned classes.", "default_enabled": True, "allowed_roles": ["admin", "teacher"]},
    # Files, Reports & Analytics
    {"key": "file_uploads", "title": "File & Document Uploads", "category": "Documents & Data", "description": "Allow validated photo, document, and question-image uploads.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    {"key": "reports", "title": "PDF Reports & Statements", "category": "Documents & Data", "description": "Enable ReportLab PDF generation for receipts, marksheets, registers, and statements.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    {"key": "analytics", "title": "Academic & Revenue Analytics", "category": "Documents & Data", "description": "Enable dashboard charts, subject/topic breakdowns, and admission analytics.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    {"key": "data_exports", "title": "CSV / Excel / Privacy Exports", "category": "Documents & Data", "description": "Allow authorized CSV/Excel exports and personal-data export packages.", "default_enabled": True, "allowed_roles": ["admin", "teacher", "student"]},
    # System
    {"key": "multi_centre_switching", "title": "Multi-Centre / Branch Switching", "category": "Platform", "description": "Enable multi-centre and branch workspace switching (keep disabled for single-institute deployments).", "default_enabled": False, "allowed_roles": ["admin"]},
    {"key": "maintenance_mode", "title": "Maintenance Mode Banner", "category": "Platform", "description": "Display a global maintenance notice and restrict non-admin write operations when enabled.", "default_enabled": False, "allowed_roles": ["admin", "developer"], "legacy_key": "maintenance_mode"},
]

FEATURE_FLAG_KEYS = tuple(f["key"] for f in FEATURE_FLAG_CATALOG)
FEATURE_FLAG_MAP = {f["key"]: f for f in FEATURE_FLAG_CATALOG}

POLICY_DEFINITIONS: List[Dict[str, Any]] = [
    {"key": "max_upload_size_mb", "label": "Max Upload Size (MB)", "type": "int", "min": 1, "max": 25, "default": "4", "group": "Uploads"},
    {"key": "session_duration_minutes", "label": "Web Session Timeout (Minutes)", "type": "int", "min": 5, "max": 120, "default": "10", "group": "Sessions"},
    {"key": "registration_min_age_minor", "label": "Minor Age Threshold (Guardian Consent)", "type": "int", "min": 13, "max": 21, "default": "18", "group": "Privacy"},
    {"key": "admission_auto_number_prefix", "label": "Admission Number Prefix", "type": "str", "default": "ADM", "group": "Admissions"},
    {"key": "attendance_min_pct_warning", "label": "Minimum Attendance Warning (%)", "type": "int", "min": 40, "max": 100, "default": "75", "group": "Attendance"},
    {"key": "fee_late_fine_per_day", "label": "Late Fee Fine Per Day (INR)", "type": "float", "min": 0, "max": 500, "default": "0", "group": "Fees"},
    {"key": "fee_grace_days", "label": "Fee Grace Period (Days)", "type": "int", "min": 0, "max": 30, "default": "10", "group": "Fees"},
    {"key": "exam_default_result_visibility", "label": "Default Exam Result Release Policy", "type": "choice", "choices": ["immediate", "manual", "after_end_date", "hidden"], "default": "immediate", "group": "Examinations"},
    {"key": "exam_ai_block_active", "label": "Block AI During Active Examinations", "type": "bool", "default": "1", "group": "Examinations"},
    {"key": "ai_max_context_notices", "label": "AI Max Notice Context Items", "type": "int", "min": 1, "max": 15, "default": "5", "group": "AI"},
    {"key": "academic_session_label", "label": "Active Academic Session", "type": "str", "default": "2026-27", "group": "Academics"},
    {"key": "notification_retention_days", "label": "Notification Retention (Days)", "type": "int", "min": 30, "max": 1825, "default": "365", "group": "Notifications"},
    {"key": "audit_log_retention_days", "label": "Security Audit Log Retention (Days, min 365)", "type": "int", "min": 365, "max": 3650, "default": "365", "group": "Retention"},
    {"key": "student_data_retention_years", "label": "Academic Record Retention (Years Post-Exit)", "type": "int", "min": 1, "max": 15, "default": "5", "group": "Retention"},
    {"key": "aadhaar_retention_days", "label": "Optional Aadhaar Retention Window (Days)", "type": "int", "min": 30, "max": 3650, "default": "365", "group": "Retention"},
    {"key": "dpo_contact_name", "label": "Privacy / Grievance Officer Name", "type": "str", "default": "Data Protection & Grievance Officer", "group": "Privacy"},
    {"key": "dpo_contact_email", "label": "Privacy / Grievance Contact Email", "type": "str", "default": "", "group": "Privacy"},
    {"key": "privacy_policy_version", "label": "Active Privacy Policy Version", "type": "str", "default": "2.0.0-DPDP", "group": "Privacy"},
]
