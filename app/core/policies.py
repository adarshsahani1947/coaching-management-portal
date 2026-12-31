"""
Centralized Authorization Policies (`app/core/policies.py`)

Single source of truth for RBAC, branch/centre scoping, sub-admin permission presets,
and class/batch ownership checks across the Coaching Management Portal.
"""

from __future__ import annotations

from typing import Any, Dict, FrozenSet, Optional, Set, Tuple

# Sub-Admin Role Presets (granular least-privilege RBAC for multi-staff institutes)
ADMIN_ROLE_PRESETS: Dict[str, FrozenSet[str]] = {
    "super_admin": frozenset({
        "manage_admins",
        "manage_fees",
        "reverse_fees",
        "lock_cash_register",
        "manage_admissions",
        "manage_academics",
        "manage_attendance",
        "manage_exams",
        "manage_mock_tests",
        "delete_mock_tests",
        "manage_settings",
        "view_audit",
    }),
    "fee_collector": frozenset({
        "manage_fees",
        "lock_cash_register",
    }),
    "admissions_officer": frozenset({
        "manage_admissions",
    }),
    "academic_coordinator": frozenset({
        "manage_academics",
        "manage_attendance",
        "manage_exams",
        "manage_mock_tests",
    }),
}


def get_admin_permissions(admin_row: Optional[Dict[str, Any]]) -> Set[str]:
    """Return effective permission set for an admin row (backward-compatible: blank role => super_admin)."""
    if not admin_row:
        return set()
    role_key = str(admin_row.get("admin_role") or "super_admin").strip().lower()
    base = set(ADMIN_ROLE_PRESETS.get(role_key, ADMIN_ROLE_PRESETS["super_admin"]))
    extra_raw = str(admin_row.get("permissions_csv") or "").strip()
    if extra_raw:
        for tok in extra_raw.split(","):
            t = tok.strip().lower()
            if t:
                base.add(t)
    return base


def admin_has_permission(admin_row: Optional[Dict[str, Any]], permission: str) -> bool:
    if not admin_row:
        return False
    if str(admin_row.get("status") or "Active") in ("Disabled", "Suspended", "Inactive"):
        return False
    return permission in get_admin_permissions(admin_row)


def admin_can_access_centre(admin_row: Optional[Dict[str, Any]], centre_id: Optional[int]) -> bool:
    """Enforce branch/centre scoping: centre_id=0 or None on admin means all centres (Super Admin)."""
    if not admin_row:
        return False
    scoped = int(admin_row.get("centre_id") or 0)
    if scoped <= 0:
        return True
    if centre_id is None or int(centre_id or 0) <= 0:
        return True
    return scoped == int(centre_id)


def teacher_matches_class_batch(
    school_class: str,
    batch: str,
    allowed_pairs: Set[Tuple[str, str]],
) -> bool:
    """Check whether `(school_class, batch)` falls under a teacher's assigned Class Teacher scope."""
    sc = (school_class or "").strip()
    sb = (batch or "").strip().lower()
    if not sc:
        return False
    return (sc, "") in allowed_pairs or (sc, sb) in allowed_pairs


def can_view_student_record(
    *,
    actor_role: str,
    actor_id: int,
    student_row: Dict[str, Any],
    teacher_allowed_pairs: Optional[Set[Tuple[str, str]]] = None,
    admin_row: Optional[Dict[str, Any]] = None,
) -> bool:
    """Canonical object-level policy for viewing a student dossier, photo, or document."""
    if actor_role == "admin":
        if admin_row is not None and not admin_can_access_centre(admin_row, student_row.get("tenant_id")):
            return False
        return True
    if actor_role == "student":
        return int(actor_id or 0) == int(student_row.get("id") or -1)
    if actor_role == "teacher":
        return teacher_matches_class_batch(
            str(student_row.get("school_class") or ""),
            str(student_row.get("batch") or ""),
            teacher_allowed_pairs or set(),
        )
    return False
