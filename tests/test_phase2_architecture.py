"""Phase 2 verification tests: policies, advisory-locked migrations, /healthz, /readyz, jobs queue, encrypted backups, and DB indexes."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict


def test_healthz_and_readyz_probes(client: Any) -> None:
    r_live = client.get("/healthz")
    assert r_live.status_code == 200
    assert r_live.get_json()["status"] == "alive"

    r_ready = client.get("/readyz")
    assert r_ready.status_code == 200
    body = r_ready.get_json()
    assert body["ok"] is True
    assert body["checks"]["main_db"] == "ok"
    assert body["checks"]["exam_db"] == "ok"


def test_centralized_policies_rbac_and_scoping() -> None:
    from app.core.policies import admin_can_access_centre, admin_has_permission, can_view_student_record

    super_adm = {"status": "Active", "admin_role": "super_admin", "centre_id": 0}
    fee_adm = {"status": "Active", "admin_role": "fee_collector", "centre_id": 2}
    disabled_adm = {"status": "Disabled", "admin_role": "super_admin", "centre_id": 0}

    assert admin_has_permission(super_adm, "delete_mock_tests") is True
    assert admin_has_permission(fee_adm, "manage_fees") is True
    assert admin_has_permission(fee_adm, "delete_mock_tests") is False
    assert admin_has_permission(disabled_adm, "manage_fees") is False

    assert admin_can_access_centre(super_adm, 2) is True
    assert admin_can_access_centre(fee_adm, 2) is True
    assert admin_can_access_centre(fee_adm, 3) is False

    stu_row = {"id": 10, "school_class": "Class 10", "batch": "Morning", "tenant_id": 2}
    assert can_view_student_record(actor_role="student", actor_id=10, student_row=stu_row) is True
    assert can_view_student_record(actor_role="student", actor_id=11, student_row=stu_row) is False
    assert can_view_student_record(actor_role="teacher", actor_id=1, student_row=stu_row, teacher_allowed_pairs={("Class 10", "morning")}) is True
    assert can_view_student_record(actor_role="teacher", actor_id=1, student_row=stu_row, teacher_allowed_pairs={("Class 9", "")}) is False
    assert can_view_student_record(actor_role="admin", actor_id=1, student_row=stu_row, admin_row=fee_adm) is True
    assert can_view_student_record(actor_role="admin", actor_id=1, student_row={**stu_row, "tenant_id": 3}, admin_row=fee_adm) is False


def test_advisory_locked_cli_migrations_and_indexes(app: Any) -> None:
    from app.database.schema import get_db_connection
    from scripts.migrate_db import run_locked_migrations

    res = run_locked_migrations()
    assert res["ok"] is True

    conn = get_db_connection()
    try:
        idx_names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
        for expected in (
            "idx_students_name_status",
            "idx_attendance_date_batch",
            "idx_fees_status_period",
            "idx_fees_receipt_no",
            "idx_bg_jobs_status",
        ):
            assert expected in idx_names, f"Missing expected index {expected}"
    finally:
        conn.close()


def test_background_job_queue_lifecycle(app: Any) -> None:
    from app.services.domains.jobs_service import enqueue_job, get_job_status, run_pending_jobs

    juid = enqueue_job("demo_export", {"batch": "Morning"}, actor_name="Test Principal")
    st0 = get_job_status(juid)
    assert st0 and st0["status"] == "queued"

    ran = run_pending_jobs({"demo_export": lambda p: {"exported_batch": p["batch"], "rows": 12}})
    assert len(ran) == 1 and ran[0]["status"] == "completed"
    st1 = get_job_status(juid)
    assert st1 and st1["status"] == "completed" and int(st1["progress_pct"]) == 100


def test_encrypted_backup_and_automated_restore_verification(app: Any, isolated_env: Dict[str, Path]) -> None:
    from scripts.backup_database import backup_database
    from scripts.verify_backup_restore import verify_backup_file

    out_dir = isolated_env["root"] / "backups"
    enc_key = "test-backup-encryption-key-2026!"
    enc_backup = backup_database(isolated_env["main_db"], out_dir, encryption_key=enc_key)
    assert enc_backup.name.endswith(".sqlite3.enc")
    assert Path(str(enc_backup) + ".sha256").is_file()

    report = verify_backup_file(enc_backup, encryption_key=enc_key)
    assert report["ok"] is True
    assert report["integrity"] == "ok"
    assert report["table_count"] >= 20
