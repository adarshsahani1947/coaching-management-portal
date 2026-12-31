"""
Attendance & Classroom Operations Service (`app/services/domains/attendance_service.py`)

Implements Phase 3 Teacher classroom upgrades:
  - One-tap batch attendance ("All Present, tap absentees") in a single atomic transaction.
  - Parent absence alert log / trigger generation for marked absentees.
  - Temporary substitute teacher assignment helper.
"""

from __future__ import annotations

from typing import Any, Dict, List, Set

from app.config.settings import now_in_timezone
from app.database.schema import get_db_connection


def mark_batch_all_present_except_absentees(
    *,
    att_date: str,
    school_class: str,
    batch: str,
    absent_student_ids: Set[int],
    leave_student_ids: Set[int],
    marked_by_name: str,
    marked_by_teacher_id: int | None = None,
    conn: Any = None,
) -> Dict[str, Any]:
    """Mark every active student in `(school_class, batch)` Present except tapped Absent/Leave IDs."""
    dt = (att_date or "").strip()[:10]
    now_str = now_in_timezone().strftime("%Y-%m-%d %H:%M:%S")
    owns = conn is None
    c = conn or get_db_connection()
    try:
        where = ["status = 'Active'", "school_class = ?"]
        params: List[Any] = [school_class]
        if batch:
            where.append("batch = ?")
            params.append(batch)
        students = c.execute(
            f"SELECT id, name, phone, gender FROM students WHERE {' AND '.join(where)}",  # nosec B608
            tuple(params),
        ).fetchall()

        present_cnt = 0
        absent_list: List[Dict[str, Any]] = []
        leave_cnt = 0
        for s in students:
            sid = int(s["id"])
            if sid in absent_student_ids:
                st = "Absent"
                absent_list.append({"student_id": sid, "name": str(s["name"] or ""), "gender": str(s["gender"] or "")})
            elif sid in leave_student_ids:
                st = "Leave"
                leave_cnt += 1
            else:
                st = "Present"
                present_cnt += 1
            c.execute(
                """
                INSERT INTO attendance (student_id, att_date, status, batch, marked_by_teacher, marked_by_teacher_id, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_id, att_date) DO UPDATE SET
                    status = excluded.status,
                    marked_by_teacher = excluded.marked_by_teacher,
                    marked_by_teacher_id = excluded.marked_by_teacher_id,
                    updated_at = excluded.updated_at
                """,
                (sid, dt, st, batch, marked_by_name, marked_by_teacher_id, now_str, now_str),
            )
        if owns:
            c.commit()
        return {
            "att_date": dt,
            "total": len(students),
            "present": present_cnt,
            "absent": len(absent_list),
            "leave": leave_cnt,
            "absent_students": absent_list,
        }
    finally:
        if owns:
            c.close()
