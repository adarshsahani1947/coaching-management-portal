"""
Flask Blueprint integrating the Separate Examination System (`exam_system/routes.py`).

Gated strictly behind `@feature_required("mock_tests")`: when disabled, the separate
examination database is never initialized or queried.
"""

from __future__ import annotations

from typing import Any

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for

from app.config.settings import get_institute_config
from app.core.decorators import feature_required, get_current_actor, roles_required
from app.core.security import api_err, api_ok
from app.modules.administration.centres_and_branches import get_active_tenant_id
from exam_system.exports.paper_pdf import generate_question_paper_pdf
from exam_system.imports.paper_importer import (
    REUSABLE_AI_PROMPT,
    export_exam_to_json,
    extract_pdf_text,
    validate_exam_import_json,
)
from exam_system.services.exam_service import (
    create_category,
    create_exam_definition,
    get_exam_with_questions,
    list_categories,
    list_exams,
    save_exam_questions,
)

exams_hub_bp = Blueprint("exams_hub", __name__)


def _staff_can_manage_cbt(actor: dict) -> bool:
    role = actor.get("role")
    if role == "admin":
        return True
    if role == "teacher" and actor.get("user_id"):
        from app.database.schema import get_db_connection
        conn = get_db_connection()
        try:
            tr = conn.execute(
                "SELECT status, COALESCE(can_manage_mock_tests, 0) AS cm FROM teachers WHERE id = ?",
                (int(actor["user_id"]),),
            ).fetchone()
            return bool(tr and str(tr["status"] or "") == "Active" and int(tr["cm"] or 0) == 1)
        finally:
            conn.close()
    return False


def _staff_owns_exam(actor: dict, exam: dict) -> bool:
    if actor.get("role") == "admin":
        return True
    from app.modules.examinations.engine import can_manage_resource
    return can_manage_resource(
        str(actor.get("role") or ""),
        int(actor.get("user_id") or 0),
        str(exam.get("created_by_role") or ""),
        exam.get("created_by_id"),
    )


@exams_hub_bp.route("/exams-hub", methods=["GET", "POST"])
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def hub_home() -> Any:
    actor = get_current_actor()
    if not _staff_can_manage_cbt(actor):
        flash("You do not have permission to manage online CBT mock tests.", "danger")
        return redirect(url_for("teacher.teacher_dashboard"))
    tid = get_active_tenant_id()
    if request.method == "POST":
        action = (request.form.get("action") or "").strip()
        if action == "create_category":
            ok, msg, _ = create_category(
                code=request.form.get("code") or "",
                name_en=request.form.get("name_en") or "",
                name_hi=request.form.get("name_hi") or "",
                description=request.form.get("description") or "",
                tenant_id=tid,
            )
            flash(msg, "success" if ok else "danger")
        elif action == "create_exam":
            ok, msg, _ = create_exam_definition(
                request.form.to_dict(),
                tenant_id=tid,
                actor_role=actor.get("role") or "admin",
                actor_id=actor.get("user_id"),
            )
            flash(msg, "success" if ok else "danger")
        return redirect(url_for("exams_hub.hub_home"))

    return render_template(
        "examinations/hub.html",
        categories=list_categories(tenant_id=tid),
        exams=list_exams(tenant_id=tid, include_drafts=True),
    )


@exams_hub_bp.route("/mocktest/ai-import", methods=["GET", "POST"])
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def ai_paper_import() -> Any:
    actor = get_current_actor()
    tid = get_active_tenant_id()
    extracted = None
    validation = None
    raw_json = ""
    if request.method == "POST":
        action = (request.form.get("action") or "validate").strip()
        if action == "extract_pdf":
            f = request.files.get("pdf_file")
            if not f or not f.filename.lower().endswith(".pdf"):
                flash("Please upload a valid .pdf question paper.", "danger")
            else:
                data = f.read(8 * 1024 * 1024 + 1)
                if len(data) > 8 * 1024 * 1024:
                    flash("Uploaded PDF exceeds the 8 MB maximum size.", "danger")
                    return redirect(url_for("exams_hub.ai_paper_import"))
                from app.core.security import validate_file_magic_bytes
                if not validate_file_magic_bytes(data, ".pdf"):
                    flash("Uploaded file is not a valid PDF document (invalid file signature).", "danger")
                else:
                    extracted = extract_pdf_text(data)
                    if not extracted.get("ok"):
                        flash(extracted.get("error") or "PDF extraction failed.", "danger")
        elif action in ("validate", "commit"):
            raw_json = (request.form.get("json_payload") or "").strip()
            validation = validate_exam_import_json(raw_json)
            if action == "commit":
                if not validation.get("ok"):
                    flash("Fix validation errors before saving to the examination database.", "danger")
                else:
                    ex_info = validation["exam"]
                    ex_info["status"] = "draft"  # Human verification before publishing!
                    ok, msg, ex_row = create_exam_definition(
                        ex_info,
                        tenant_id=tid,
                        actor_role=actor.get("role") or "admin",
                        actor_id=actor.get("user_id"),
                    )
                    if ok and ex_row:
                        saved = save_exam_questions(
                            int(ex_row["id"]),
                            validation["questions"],
                            tenant_id=tid,
                            imported_by=str(actor.get("name") or actor.get("role") or "admin"),
                            actor_role=actor.get("role") or "admin",
                            actor_id=actor.get("user_id"),
                        )
                        flash(f"Imported {saved} question(s) into '{ex_row['title']}' (saved as Draft for review).", "success")
                        return redirect(url_for("exams_hub.paper_preview", exam_id=ex_row["id"]))
                    flash(msg, "danger")

    return render_template(
        "examinations/ai_import.html",
        ai_prompt=REUSABLE_AI_PROMPT,
        categories=list_categories(tenant_id=tid),
        extracted=extracted,
        validation=validation,
        raw_json=raw_json,
    )


@exams_hub_bp.route("/mocktest/ai-import/load-json", methods=["GET", "POST"])
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def json_paper_loader() -> Any:
    """
    Dedicated HTML review/loader page for examination `.json` files.
    Displays ALL questions, options (correct option(s) already selected/checked),
    tables, passages/essays/paragraphs, safe images, and explanations (with
    [AI Generated] badge where marked), plus standalone offline HTML export
    and one-click Save as Draft to the Exam DB.
    """
    actor = get_current_actor()
    tid = get_active_tenant_id()
    raw_json = ""
    validation = None
    filename = ""

    if request.method == "POST":
        action = (request.form.get("action") or "preview").strip()
        up_file = request.files.get("json_file")
        if up_file and up_file.filename:
            filename = str(up_file.filename)[:160]
            data = up_file.read(10 * 1024 * 1024 + 1)
            if len(data) > 10 * 1024 * 1024:
                flash("JSON file exceeds the 10 MB maximum size.", "danger")
            else:
                raw_json = data.decode("utf-8", errors="replace")
        else:
            raw_json = (request.form.get("json_payload") or "").strip()
            if len(raw_json.encode("utf-8")) > 10 * 1024 * 1024:
                flash("JSON payload exceeds the 10 MB maximum size.", "danger")
                raw_json = ""

        if raw_json:
            validation = validate_exam_import_json(raw_json)
            if action == "commit":
                if not validation.get("ok"):
                    flash("Fix validation errors before saving to the examination database.", "danger")
                else:
                    ex_info = dict(validation["exam"])
                    ex_info["status"] = "draft"
                    ok, msg, ex_row = create_exam_definition(
                        ex_info,
                        tenant_id=tid,
                        actor_role=actor.get("role") or "admin",
                        actor_id=actor.get("user_id"),
                    )
                    if ok and ex_row:
                        saved = save_exam_questions(
                            int(ex_row["id"]),
                            validation["questions"],
                            tenant_id=tid,
                            source_filename=filename or "json_loader",
                            imported_by=str(actor.get("name") or actor.get("role") or "admin"),
                            actor_role=actor.get("role") or "admin",
                            actor_id=actor.get("user_id"),
                        )
                        flash(f"Loaded and saved {saved} question(s) into '{ex_row['title']}' as Draft.", "success")
                        return redirect(url_for("exams_hub.paper_preview", exam_id=ex_row["id"]))
                    flash(msg, "danger")

    return render_template(
        "examinations/json_paper_loader.html",
        validation=validation,
        raw_json=raw_json,
        filename=filename,
        ai_prompt=REUSABLE_AI_PROMPT,
    )


@exams_hub_bp.route("/mocktest/tests/<int:exam_id>/paper-preview")
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def paper_preview(exam_id: int) -> Any:
    actor = get_current_actor()
    if not _staff_can_manage_cbt(actor):
        flash("You do not have permission to preview exam papers.", "danger")
        return redirect(url_for("teacher.teacher_dashboard"))
    exam = get_exam_with_questions(exam_id, tenant_id=get_active_tenant_id(), include_answers=True)
    if not exam:
        flash("Examination not found in the examination database.", "warning")
        return redirect(url_for("exams_hub.hub_home"))
    if not _staff_owns_exam(actor, exam):
        flash("You do not have permission to access another instructor's exam paper.", "danger")
        return redirect(url_for("exams_hub.hub_home"))
    return render_template("examinations/paper_preview.html", exam=exam, is_staff=True)


@exams_hub_bp.route("/mocktest/tests/<int:exam_id>/paper.pdf")
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def paper_pdf(exam_id: int) -> Any:
    actor = get_current_actor()
    if not _staff_can_manage_cbt(actor):
        return api_err("Permission denied.", 403)
    lang_mode = (request.args.get("lang") or "both").strip().lower()
    if lang_mode not in ("hi", "en", "both"):
        lang_mode = "both"
    cols = (request.args.get("cols") or "auto").strip().lower()
    if cols not in ("auto", "1", "2"):
        cols = "auto"
    raw_split = (request.args.get("split") or "1").strip().lower()
    split_qs = raw_split not in ("0", "false", "no", "off")
    ak_rows_raw = request.args.get("ak_rows", type=int)
    ak_rows = max(5, min(25, int(ak_rows_raw))) if ak_rows_raw else 10
    want_key = request.args.get("answer_key") in ("1", "true", "yes")
    exam = get_exam_with_questions(exam_id, tenant_id=get_active_tenant_id(), include_answers=want_key)
    if not exam:
        return api_err("Examination not found.", 404)
    if not _staff_owns_exam(actor, exam):
        return api_err("You do not have permission to access another instructor's exam paper.", 403)
    cfg = get_institute_config()
    logo_rel = str(cfg.get("LOGO_PATH") or "image/logo.jpg").strip().lstrip("/").replace("\\", "/")
    import os as _os
    logo_cand = _os.path.join(_os.getcwd(), "app", "static", logo_rel)
    pdf_bytes = generate_question_paper_pdf(
        exam,
        institute_name=str(cfg.get("INSTITUTE_FULL_NAME") or cfg.get("INSTITUTE_NAME") or "Coaching Management Portal"),
        logo_path=logo_cand if _os.path.isfile(logo_cand) else None,
        language_mode=lang_mode,
        columns=cols,
        split_questions=split_qs,
        answer_key_rows=ak_rows,
        include_answer_key=want_key,
        allow_answer_key=True,
    )
    suffix = "with-key" if want_key else "student"
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'inline; filename="exam_{exam_id}_{lang_mode}_{suffix}.pdf"'},
    )


@exams_hub_bp.route("/mocktest/tests/<int:exam_id>/export.json")
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def export_json(exam_id: int) -> Any:
    actor = get_current_actor()
    if not _staff_can_manage_cbt(actor):
        return api_err("Permission denied.", 403)
    exam = get_exam_with_questions(exam_id, tenant_id=get_active_tenant_id(), include_answers=True)
    if not exam or not _staff_owns_exam(actor, exam):
        return api_err("Examination not found or access denied.", 404)
        return api_err("Examination not found.", 404)
    return Response(
        export_exam_to_json(exam),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="exam_{exam_id}.json"'},
    )


@exams_hub_bp.route("/api/v1/exams-hub/validate-json", methods=["POST"])
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def api_validate_import_json() -> Any:
    body = request.get_json(silent=True) or {}
    payload = body.get("payload") if "payload" in body else body
    res = validate_exam_import_json(payload)
    return api_ok(res, 200 if res.get("ok") else 400)
