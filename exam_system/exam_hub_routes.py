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


@exams_hub_bp.route("/exams-hub", methods=["GET", "POST"])
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def hub_home() -> Any:
    actor = get_current_actor()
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
                data = f.read(8 * 1024 * 1024)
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
@roles_required("admin", "teacher", "student")
def paper_preview(exam_id: int) -> Any:
    actor = get_current_actor()
    is_staff = actor.get("role") in ("admin", "teacher")
    exam = get_exam_with_questions(exam_id, tenant_id=get_active_tenant_id(), include_answers=is_staff)
    if not exam or (not is_staff and str(exam.get("status") or "").lower() != "published"):
        flash("Examination not found in the examination database.", "warning")
        return redirect(url_for("exams_hub.hub_home") if is_staff else url_for("student.student_dashboard"))
    return render_template("examinations/paper_preview.html", exam=exam, is_staff=is_staff)


@exams_hub_bp.route("/mocktest/tests/<int:exam_id>/paper.pdf")
@feature_required("practice_tests")
@roles_required("admin", "teacher", "student")
def paper_pdf(exam_id: int) -> Any:
    actor = get_current_actor()
    is_staff = actor.get("role") in ("admin", "teacher")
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
    exam = get_exam_with_questions(exam_id, tenant_id=get_active_tenant_id(), include_answers=is_staff and want_key)
    if not exam or (not is_staff and str(exam.get("status") or "").lower() != "published"):
        return api_err("Examination not found.", 404)
    cfg = get_institute_config()
    pdf_bytes = generate_question_paper_pdf(
        exam,
        institute_name=str(cfg.get("INSTITUTE_FULL_NAME") or cfg.get("INSTITUTE_NAME") or "AS Institute"),
        language_mode=lang_mode,
        columns=cols,
        split_questions=split_qs,
        answer_key_rows=ak_rows,
        include_answer_key=want_key,
        allow_answer_key=is_staff,
    )
    suffix = "with-key" if (want_key and is_staff) else "student"
    return Response(
        pdf_bytes,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'inline; filename="exam_{exam_id}_{lang_mode}_{suffix}.pdf"'},
    )


@exams_hub_bp.route("/mocktest/tests/<int:exam_id>/export.json")
@feature_required("practice_tests")
@roles_required("admin", "teacher")
def export_json(exam_id: int) -> Any:
    exam = get_exam_with_questions(exam_id, tenant_id=get_active_tenant_id(), include_answers=True)
    if not exam:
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
