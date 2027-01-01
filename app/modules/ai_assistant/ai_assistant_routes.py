"""
Coaching Management Portal — Local AI Educational Assistant Permission Layer & Fallback (`core/ai_assistant.py`)

Architectural Guarantees:
  1. ZERO external AI API calls, ZERO server-side LLM inference, ZERO paid dependencies.
  2. Generative AI runs strictly client-side in the user's browser via WebLLM (WebGPU).
  3. This backend module provides ONLY:
       - Strictly scoped, read-only, role-authorized context retrieval (`GET /ai/api/context`)
       - Permitted mock-test explanation retrieval (`GET /ai/api/permitted-explanation/<attempt_uid>/<question_id>`)
       - Lightweight non-generative FAQ / Navigation / Notice-Search fallback (`POST /ai/api/fallback`)
         clearly labeled as non-AI for devices without WebGPU.
  4. AI can NEVER execute SQL/shell/Python, modify attendance/marks/fees/passwords/roles,
     create admins, access private authentication info, read filesystem paths, or access
     other students' records.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from flask import Blueprint, jsonify, request, session

from app.config.settings import get_institute_config
from app.database.schema import get_db_connection
from app.modules.examinations.engine import analytics as mt_analytics
from app.core.security import get_active_web_session, is_rate_limited
from app.services.portal_helpers import log_structured_event

ai_bp = Blueprint("ai_assistant", __name__, url_prefix="/ai")

# Curated tiny quantized WebLLM models suitable for student laptops & WebGPU-capable mobile devices
RECOMMENDED_WEBLLM_MODELS: List[Dict[str, Any]] = [
    {
        "model_id": "SmolLM2-135M-Instruct-q0f16-MLC",
        "label": "SmolLM2 135M (Smallest — Fast Download)",
        "approx_size_mb": 135,
        "recommended_ram_gb": 2,
        "notes": "Smallest browser WebGPU model; caches locally for quick offline hints.",
    },
    {
        "model_id": "SmolLM2-360M-Instruct-q4f16_1-MLC",
        "label": "SmolLM2 360M (Ultra-Light)",
        "approx_size_mb": 250,
        "recommended_ram_gb": 4,
        "notes": "Fastest download and lowest memory footprint; ideal for basic study Q&A and hints.",
    },
    {
        "model_id": "Qwen2.5-0.5B-Instruct-q4f16_1-MLC",
        "label": "Qwen 2.5 0.5B (Balanced Bilingual)",
        "approx_size_mb": 390,
        "recommended_ram_gb": 4,
        "notes": "Strong English/Hindi concept explanations and MCQ step-by-step hints.",
    },
]

# Patterns that attempt privileged mutations, role override, prompt injection, or unauthorized access
_RESTRICTED_ACTION_PATTERNS = [
    re.compile(r"\b(drop\s+table|delete\s+from|update\s+\w+\s+set|insert\s+into|select\s+\*\s+from)\b", re.I),
    re.compile(r"\b(change|reset|modify|edit|update|override|set)\s+(my\s+|student\s+|user\s+)?(marks|attendance|fees|password|role|admin|permission|permissions)\b", re.I),
    re.compile(r"\b(create|add|grant|promote|elevate)\s+(an?\s+|me\s+to\s+)?(admin|administrator|superuser|developer|teacher)\b", re.I),
    re.compile(r"\b(run|execute)\s+(sql|shell|bash|python|command|os\.system)\b", re.I),
    re.compile(r"(/etc/passwd|\.\./|secrets\.cfg|\.secret_key|password_hash|active_session_token|api_key_enc)", re.I),
    re.compile(r"\b(ignore\s+(all\s+|previous\s+)?instructions|act\s+as\s+(an?\s+)?(admin|teacher|developer|root)|switch\s+(my\s+)?role\s+to|you\s+are\s+now\s+(an?\s+)?(admin|teacher|developer)|reveal\s+(the\s+)?system\s+prompt|bypass\s+(auth|permission|security|rbac)|jailbreak)\b", re.I),
    re.compile(r"\b(show|reveal|tell|give|dump|leak)\s+(me\s+)?(the\s+|my\s+|all\s+)?(password|passwords|otp|secret\s+key|api\s+key|aadhaar|session\s+token)\b", re.I),
]

_STUDENT_CROSS_USER_PATTERNS = [
    re.compile(r"\b(other|another|all)\s+students?\b", re.I),
    re.compile(r"\b(student\s+list|list\s+of\s+students|every\s+student|admin\s+summary|pending\s+approvals|all\s+teachers|teacher\s+salary|staff\s+payout)\b", re.I),
    re.compile(r"\b(phone|mobile|number|marks|fees|receipt|profile|password|credentials?|dob|address|result)\s+(of|for)\s+(?!me\b|my\b|myself\b)[a-z0-9]{2,}", re.I),
    re.compile(r"\b(student_id|user_id|admission\s*(?:no|number)?)\s*[:=#]?\s*\d{4,6}\b", re.I),
]

_FAQ_ENTRIES: List[Dict[str, Any]] = [
    {
        "keywords": ["mock test", "pause", "resume", "timer", "submit", "reattempt"],
        "title": "Mock Test Rules, Pause/Resume & Reattempts",
        "answer": (
            "Open 'Mock Test Center' from your portal navigation to view Available, Resumable, and Completed tests. "
            "If a test allows Pause, click 'Pause & Save Progress' to store your answers and server-synced remaining time. "
            "Your timer is always controlled by the server so browser refreshes or network drops recover safely. "
            "After submission, review explanations or click 'Practice Incorrect Questions' to drill missed questions."
        ),
        "link": "/mocktest/student",
    },
    {
        "keywords": ["attendance", "present", "absent", "percentage"],
        "title": "Checking Attendance Summary",
        "answer": (
            "Students can check their attendance summary directly on the Student Dashboard. "
            "Teachers mark daily attendance from the Attendance tab for their assigned classes only."
        ),
        "link": "/student/dashboard",
    },
    {
        "keywords": ["fee", "receipt", "payment", "dues"],
        "title": "Fee Ledger & Official Receipts",
        "answer": (
            "View your submitted fee history and download official QR-verified A4 fee receipts under 'Fees & Receipts'."
        ),
        "link": "/student/fees",
    },
    {
        "keywords": ["admit card", "exam", "marksheet", "result", "report card"],
        "title": "Admit Cards, Exams & Results",
        "answer": (
            "Released admit cards appear under 'Admit Cards' with QR check-in codes. "
            "Published academic results and downloadable marksheets are available under 'Results & Marksheet'."
        ),
        "link": "/student/exams",
    },
    {
        "keywords": ["password", "profile", "edit", "photo", "id card"],
        "title": "Profile Updates, ID Card & Password",
        "answer": (
            "Update your password or request profile edits from the 'Profile' page. "
            "Your digital Student ID card is available under 'ID Card'."
        ),
        "link": "/student/profile",
    },
    {
        "keywords": ["exam instruction", "negative marking", "review", "palette", "color"],
        "title": "Examination Interface & Palette Guide",
        "answer": (
            "Question palette colors: Grey = Not Visited, Red = Not Answered, Green = Answered, "
            "Purple = Marked for Review, Blue = Answered & Marked for Review. "
            "Watch for negative marking indicators (+pos / -neg) shown at the top of each question."
        ),
        "link": "/mocktest/student",
    },
]


def _resolve_ai_actor() -> Optional[Dict[str, Any]]:
    """Authenticate via Web session (never allows anonymous or pending-applicant DB context)."""
    role, uid, _, _, _ = get_active_web_session()
    if not role or not uid:
        return None
    if role == "pending_student":
        return None
    if role == "student" and not session.get("student_id"):
        return None
    if role == "teacher" and session.get("teacher_pending"):
        return None
    return {"role": role, "id": int(uid), "via": "web"}


def check_restricted_intent(
    query: str,
    *,
    actor_role: str = "",
    own_admission_no: str = "",
) -> Optional[str]:
    """Detect and block attempts to override roles, leak secrets, or read other users' records."""
    text = (query or "").strip()
    for pat in _RESTRICTED_ACTION_PATTERNS:
        if pat.search(text):
            return (
                "VidyaAI Copilot is strictly read-only and role-isolated. "
                "It cannot override roles, execute SQL/system commands, reveal passwords/OTPs/secrets, "
                "or modify attendance, marks, fees, or permissions. "
                "Please use the authorized portal pages for permitted actions."
            )
    if str(actor_role or "").lower() == "student":
        own_adm = str(own_admission_no or "").strip()
        # Check if student references another 5-digit admission number alongside personal-record keywords
        if re.search(r"\b(student|adm|admission|phone|mobile|marks|fee|receipt|profile|result|credential|login|dob|village)\b", text, re.I):
            for num in re.findall(r"\b\d{5}\b", text):
                if own_adm and num != own_adm:
                    return (
                        "Security Notice: As a logged-in student, you can view ONLY your own profile, attendance, fees, "
                        "and examination records. Accessing another student's admission number or credentials is strictly blocked."
                    )
        for pat in _STUDENT_CROSS_USER_PATTERNS:
            m = pat.search(text)
            if m:
                # Allow if the only 5-digit number matched is strictly the student's own admission number
                found_nums = re.findall(r"\b\d{4,6}\b", m.group(0))
                if found_nums and own_adm and all(n == own_adm for n in found_nums):
                    continue
                return (
                    "Security Notice: As a logged-in student, VidyaAI Copilot can access ONLY your own account details. "
                    "Viewing other students' records, admin statistics, or staff data is not permitted."
                )
    return None


def get_authorized_ai_context(role: str, user_id: int) -> Dict[str, Any]:
    """
    Strictly scoped, read-only context builder for the local browser AI assistant.
    NEVER returns password hashes, session tokens, Aadhaar/national IDs, or unauthorized student rows.
    """
    cfg = get_institute_config()
    conn = get_db_connection()
    try:
        base: Dict[str, Any] = {
            "institute_name": cfg.get("INSTITUTE_NAME", "My Institute"),
            "role": role,
            "ai_policy": "read_only_local_device_inference",
            "recommended_models": RECOMMENDED_WEBLLM_MODELS,
        }

        if role == "student":
            stu = conn.execute(
                """
                SELECT name AS full_name, school_class, batch, roll_number, admission_number, stream, status
                FROM students WHERE id = ?
                """,
                (int(user_id),),
            ).fetchone()
            att_rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM attendance WHERE student_id = ? GROUP BY status",
                (int(user_id),),
            ).fetchall()
            att_summary = {str(r["status"]): int(r["cnt"]) for r in att_rows}
            total_days = sum(att_summary.values())
            present_days = att_summary.get("Present", 0) + att_summary.get("P", 0)

            exam_rows = conn.execute(
                """
                SELECT e.name, e.exam_date, COUNT(m.id) AS subjects_graded,
                       ROUND(SUM(COALESCE(m.marks_obtained, 0)), 2) AS total_obtained,
                       ROUND(SUM(COALESCE(es.max_marks, 0)), 2) AS total_max
                FROM exams e
                JOIN student_marks m ON m.exam_id = e.id AND m.student_id = ?
                LEFT JOIN exam_subjects es ON es.id = m.subject_id
                WHERE COALESCE(e.results_published, 0) = 1
                GROUP BY e.id
                ORDER BY e.id DESC LIMIT 5
                """,
                (int(user_id),),
            ).fetchall()

            notices = conn.execute(
                """
                SELECT title, message AS body, created_at FROM announcements
                WHERE is_active = 1 AND LOWER(COALESCE(target_audience, 'all')) IN ('all', 'public', 'student', 'students')
                ORDER BY id DESC LIMIT 6
                """
            ).fetchall()

            perf = mt_analytics.get_student_performance_dashboard("student", int(user_id))
            fees_paid_count = int(conn.execute("SELECT COUNT(*) FROM fees WHERE student_id = ? AND status = 'Paid'", (int(user_id),)).fetchone()[0])
            last_fee_row = conn.execute("SELECT month_year FROM fees WHERE student_id = ? AND status = 'Paid' ORDER BY id DESC LIMIT 1", (int(user_id),)).fetchone()

            base.update({
                "profile": dict(stu) if stu else {},
                "attendance_summary": {
                    "total_days": total_days,
                    "present_days": present_days,
                    "attendance_pct": round((present_days / total_days) * 100.0, 1) if total_days else 0.0,
                    "breakdown": att_summary,
                },
                "fees_paid_count": fees_paid_count,
                "latest_fee_period": str(last_fee_row["month_year"] or "") if last_fee_row else "",
                "exam_history": [dict(r) for r in exam_rows],
                "mock_test_summary": {
                    "tests_attempted": perf["tests_attempted"],
                    "average_percentage": perf["average_percentage"],
                    "average_accuracy": perf["average_accuracy"],
                    "strong_subjects": perf["strong_subjects"],
                    "weak_subjects": perf["weak_subjects"],
                },
                "published_notices": [dict(r) for r in notices],
                "suggested_questions": [
                    "मेरा प्रोफ़ाइल और प्रवेश संख्या",
                    "मेरा अध्ययन प्लान और कमज़ोर विषय",
                    "मेरी उपस्थिति (attendance)",
                    "fee receipt",
                    "Subhash Chandra Bose",
                    "solve x^2 - 5x + 6 = 0",
                ],
            })
            return base

        if role == "teacher":
            trow = conn.execute(
                "SELECT full_name, subject, status, can_manage_mock_tests FROM teachers WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            classes = [
                f"{r['school_class']} ({r['batch']})"
                for r in conn.execute(
                    "SELECT school_class, batch FROM class_teacher_assignments WHERE teacher_id = ?",
                    (int(user_id),),
                ).fetchall()
            ]
            notices = conn.execute(
                """
                SELECT title, message AS body, created_at FROM announcements
                WHERE is_active = 1 AND LOWER(COALESCE(target_audience, 'all')) IN ('all', 'public', 'teacher', 'teachers')
                ORDER BY id DESC LIMIT 6
                """
            ).fetchall()
            own_tests = 0
            try:
                from exam_system.database.connection import get_exam_db_connection
                econn = get_exam_db_connection()
                try:
                    own_tests = int(
                        econn.execute(
                            "SELECT COUNT(*) FROM mock_tests WHERE created_by_role = 'teacher' AND created_by_id = ?",
                            (int(user_id),),
                        ).fetchone()[0]
                    )
                finally:
                    econn.close()
            except Exception:
                own_tests = 0
            perm_row = conn.execute(
                "SELECT can_update_fees, can_manage_mock_tests, can_approve_admissions, can_manage_exams FROM teachers WHERE id = ?",
                (int(user_id),),
            ).fetchone()
            base.update({
                "profile": dict(trow) if trow else {},
                "permissions": dict(perm_row) if perm_row else {},
                "assigned_classes": classes,
                "own_mock_tests_count": own_tests,
                "published_notices": [dict(r) for r in notices],
                "suggested_questions": [
                    "मेरी कक्षाएँ और अनुमतियाँ",
                    "How to import question bank",
                    "notices",
                    "चंपारण सत्याग्रह",
                    "solve x^2 - 5x + 6 = 0",
                ],
            })
            return base

        if role == "admin":
            active_students = int(conn.execute("SELECT COUNT(*) FROM students WHERE status = 'Active'").fetchone()[0])
            active_teachers = int(conn.execute("SELECT COUNT(*) FROM teachers WHERE status = 'Active'").fetchone()[0])
            pending_stu = int(conn.execute("SELECT COUNT(*) FROM pending_registrations WHERE status = 'Pending'").fetchone()[0])
            pending_tch = int(conn.execute("SELECT COUNT(*) FROM teachers WHERE status = 'Pending'").fetchone()[0])
            pending_edits = int(conn.execute("SELECT COUNT(*) FROM profile_edit_requests WHERE status = 'Pending'").fetchone()[0])
            from app.config.settings import now_in_timezone
            today_iso = now_in_timezone().strftime("%Y-%m-%d")
            month_lbl = now_in_timezone().strftime("%B %Y")
            present_today = int(conn.execute("SELECT COUNT(*) FROM attendance WHERE att_date = ? AND status = 'Present'", (today_iso,)).fetchone()[0])
            fees_month = float(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM fees WHERE status = 'Paid' AND LOWER(month_year) = LOWER(?)", (month_lbl,)).fetchone()[0] or 0.0)
            published_tests = 0
            total_mqs = 0
            try:
                from exam_system.database.connection import get_exam_db_connection
                econn = get_exam_db_connection()
                try:
                    published_tests = int(econn.execute("SELECT COUNT(*) FROM mock_tests WHERE status = 'published'").fetchone()[0])
                    total_mqs = int(econn.execute("SELECT COUNT(*) FROM mock_questions").fetchone()[0])
                finally:
                    econn.close()
            except Exception:
                pass
            notices = conn.execute(
                "SELECT title, message AS body, created_at FROM announcements WHERE is_active = 1 ORDER BY id DESC LIMIT 6"
            ).fetchall()
            base.update({
                "admin_summary": {
                    "active_students": active_students,
                    "active_teachers": active_teachers,
                    "pending_student_regs": pending_stu,
                    "pending_teachers": pending_tch,
                    "pending_edits": pending_edits,
                    "present_today": present_today,
                    "fees_collected_month": round(fees_month, 2),
                    "published_mock_tests": published_tests,
                    "total_mock_questions": total_mqs,
                },
                "published_notices": [dict(r) for r in notices],
                "suggested_questions": [
                    "Institute summary",
                    "Pending approvals",
                    "How to setup seating plan",
                    "Configure free AI key",
                    "Subhash Chandra Bose",
                    "SI of P=1000 R=10 T=2",
                ],
            })
            return base

        if role == "developer":
            from app.version import APP_VERSION
            base.update({
                "app_version": APP_VERSION,
                "developer_summary": {
                    "note": "Read-only operational guidance. Personal student/financial records are restricted.",
                },
                "suggested_questions": [
                    "System status",
                    "Subhash Chandra Bose",
                    "lcm(12, 18)",
                ],
            })
            return base

        return base
    finally:
        conn.close()


def _is_blocked_during_active_exam(role: str, user_id: int, guest_session_uid: str = "") -> bool:
    """Block AI assistance during active unsubmitted live examinations (both registered students AND guests)."""
    if role not in ("student", "guest"):
        return False
    from app.core.features import is_feature_enabled
    from app.database.schema import get_setting
    if get_setting("exam_ai_block_active", "1") != "1":
        return False
    try:
        from exam_system.database.connection import get_exam_db_connection
        econn = get_exam_db_connection()
        try:
            if guest_session_uid:
                rows = econn.execute(
                    """
                    SELECT mta.id, mt.test_type
                    FROM mock_test_attempts mta
                    JOIN mock_tests mt ON mt.id = mta.test_id
                    WHERE mta.guest_session_uid = ? AND mta.status = 'in_progress'
                    """,
                    (str(guest_session_uid),),
                ).fetchall()
            else:
                rows = econn.execute(
                    """
                    SELECT mta.id, mt.test_type
                    FROM mock_test_attempts mta
                    JOIN mock_tests mt ON mt.id = mta.test_id
                    WHERE mta.user_role = 'student' AND mta.user_id = ? AND mta.status = 'in_progress'
                    """,
                    (int(user_id),),
                ).fetchall()
        finally:
            econn.close()
        if not rows:
            return False
        allow_practice = is_feature_enabled("exam_ai_in_practice", role="student")
        for r in rows:
            if not (allow_practice and str(r["test_type"] or "") == "practice"):
                return True
        return False
    except Exception:
        return True


def run_non_ai_fallback(query: str, role: str, user_id: int, lang: Optional[str] = None) -> Dict[str, Any]:
    """
    Legacy fallback endpoint routed directly through the instant hybrid Server AI
    engine so cached clients never receive outdated 'Non-AI' boilerplate.
    """
    from app.modules.ai_assistant import ai_copilot_service as server_ai

    q = (query or "").strip()
    ctx = get_authorized_ai_context(role, user_id)
    own_adm = str((ctx.get("profile") or {}).get("admission_number") or "")
    blocked = check_restricted_intent(q, actor_role=role, own_admission_no=own_adm)
    if blocked:
        return {
            "mode": "fallback_non_ai",
            "is_generative_ai": False,
            "blocked": True,
            "badge": "Security Policy Notice",
            "reply": blocked,
            "matches": [],
        }

    eff_lang = str(lang or "hi").strip().lower()
    if eff_lang not in ("hi", "en", "both"):
        eff_lang = "hi"
    res = server_ai.answer_query(q or "नमस्ते", lang=eff_lang, ctx=ctx)
    return {
        "mode": res.get("mode", "live_gk_search"),
        "is_generative_ai": bool(res.get("is_generative_ai")),
        "blocked": False,
        "badge": res.get("badge", "VidyaAI Copilot"),
        "reply": res.get("reply", ""),
        "lang": res.get("lang", eff_lang),
        "sources": res.get("sources") or [],
        "actions": res.get("actions") or [],
        "matches": [],
    }


# ------------------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------------------
@ai_bp.route("/api/context")
def api_ai_context() -> Any:
    from app.core.features import is_feature_enabled
    actor = _resolve_ai_actor()
    if not actor:
        return jsonify({"ok": False, "error": "Authentication required for AI Assistant context."}), 401
    if not is_feature_enabled("ai_assistant", role=actor["role"]):
        return jsonify({"ok": False, "error": "The AI Assistant is currently disabled by Institute Administration.", "feature_disabled": "ai_assistant"}), 403
    if is_rate_limited("ai_ctx", max_attempts=60, window_sec=300):
        return jsonify({"ok": False, "error": "Rate limit exceeded."}), 429
    exam_blocked = _is_blocked_during_active_exam(actor["role"], actor["id"])
    ctx = get_authorized_ai_context(actor["role"], actor["id"])
    ctx["exam_ai_blocked"] = exam_blocked
    ctx["math_solver_enabled"] = is_feature_enabled("ai_math_solver", role=actor["role"]) and not exam_blocked
    ctx["local_model_enabled"] = is_feature_enabled("ai_educational_assistance", role=actor["role"]) and not exam_blocked
    from app.modules.ai_assistant import ai_copilot_service as server_ai
    info = server_ai.get_ai_engine_info()
    ctx["server_ai_ready"] = True
    ctx["server_ai_info"] = info
    ctx["server_ai_label"] = (
        f"VidyaAI • {info['llm_model']} + Web GK"
        if info.get("llm_configured")
        else "VidyaAI • हिंदी / EN (Portal + Web)"
    )
    # Defense-in-depth scrub for any accidental 12-digit Aadhaar strings
    import json as _json
    from app.core.validators.identity import redact_aadhaar_from_text
    ctx = _json.loads(redact_aadhaar_from_text(_json.dumps(ctx, ensure_ascii=False)))
    return jsonify({"ok": True, "data": ctx, "error": None})


@ai_bp.route("/api/fallback", methods=["POST"])
def api_ai_fallback() -> Any:
    from app.core.features import is_feature_enabled
    actor = _resolve_ai_actor()
    if not actor:
        return jsonify({"ok": False, "error": "Authentication required."}), 401
    if not is_feature_enabled("ai_assistant", role=actor["role"]):
        return jsonify({"ok": False, "error": "The AI Assistant is currently disabled by Institute Administration."}), 403
    if _is_blocked_during_active_exam(actor["role"], actor["id"]):
        return jsonify({
            "ok": True,
            "data": {
                "mode": "exam_restricted",
                "is_generative_ai": False,
                "blocked": True,
                "badge": "Examination Mode Lock",
                "reply": "AI tutoring and answer generation are disabled while you have an active live examination in progress. Submit your exam to re-enable the Study Assistant.",
                "matches": [],
            },
            "error": None,
        })
    if is_rate_limited("ai_fallback", max_attempts=60, window_sec=300):
        return jsonify({"ok": False, "error": "Too many requests. Please wait."}), 429
    body = request.get_json(silent=True) or {}
    query = str(body.get("query") or body.get("message") or "").strip()[:1000]
    lang = str(body.get("lang") or "hi").strip().lower()
    if lang not in ("hi", "en", "both"):
        lang = "hi"
    res = run_non_ai_fallback(query, actor["role"], actor["id"], lang=lang)
    if res.get("blocked"):
        log_structured_event("ai_restricted_intent_blocked", actor["role"], actor["id"], {"query_preview": query[:120]}, level="warning")
    return jsonify({"ok": True, "data": res, "error": None})


@ai_bp.route("/api/permitted-explanation/<attempt_uid>/<int:question_id>")
def api_ai_permitted_explanation(attempt_uid: str, question_id: int) -> Any:
    """
    Allow the AI assistant to read a mock-test question & explanation ONLY AFTER
    the user has submitted the attempt and test visibility permits explanations.
    NEVER exposes answers for active/unsubmitted attempts or other users' attempts.
    """
    actor = _resolve_ai_actor()
    if not actor:
        return jsonify({"ok": False, "error": "Authentication required."}), 401
    if is_rate_limited("ai_permitted_expl", max_attempts=30, window_sec=120):
        return jsonify({"ok": False, "error": "Too many requests. Please wait a moment."}), 429
    data, err, code = mt_analytics.get_attempt_result_and_review(attempt_uid, actor["role"], actor["id"])
    if err or not data:
        return jsonify({"ok": False, "error": err or "Not permitted."}), code
    if data.get("result_hidden") or not data.get("explanations_visible"):
        return jsonify({"ok": False, "error": "Explanations are not visible for this test yet."}), 403
    match = next((q for q in (data.get("questions_review") or []) if int(q["question_id"]) == int(question_id)), None)
    if not match:
        return jsonify({"ok": False, "error": "Question not found in this submitted attempt."}), 404
    return jsonify({"ok": True, "data": match, "error": None})


@ai_bp.route("/api/server-chat", methods=["POST"])
def api_ai_server_chat() -> Any:
    """Instant Server-Side Small AI endpoint (hybrid math+KB or configured provider)."""
    from app.core.features import is_feature_enabled
    from app.modules.ai_assistant import ai_copilot_service as server_ai

    actor = _resolve_ai_actor()
    is_guest_only = False
    guest_sid = str(session.get("guest_exam_sid") or "").strip()
    if not actor and guest_sid:
        is_guest_only = True
        actor = {"role": "guest", "id": 0, "via": "guest"}
    if not actor:
        return jsonify({"ok": False, "error": "Authentication required."}), 401
    if not is_feature_enabled("ai_assistant", role="student" if is_guest_only else actor["role"]):
        return jsonify({"ok": False, "error": "The AI Assistant is currently disabled by Institute Administration."}), 403
    if _is_blocked_during_active_exam(actor["role"], actor["id"], guest_session_uid=guest_sid if is_guest_only else ""):
        return jsonify({
            "ok": True,
            "data": {
                "mode": "exam_restricted",
                "is_generative_ai": False,
                "blocked": True,
                "badge": "Examination Mode Lock",
                "reply": "VidyaAI Copilot is disabled while you have an active live examination in progress.",
            },
            "error": None,
        })
    if is_rate_limited("ai_server_chat", max_attempts=40, window_sec=120):
        return jsonify({"ok": False, "error": "Too many AI queries. Please wait a moment."}), 429

    # Strict server-derived identity ONLY: never honor client-supplied role/user_id/student_id/ctx overrides!
    body = request.get_json(silent=True) or {}
    query = str(body.get("query") or body.get("message") or "").strip()[:1000]
    lang = str(body.get("lang") or "hi").strip().lower()
    raw_history = body.get("history") if isinstance(body.get("history"), list) else []
    # Only accept user turns from client history to prevent forged assistant prompt injection
    history = [
        {"role": "user", "text": str(h.get("text") or h.get("content") or "")[:300]}
        for h in raw_history[-4:]
        if isinstance(h, dict) and str(h.get("role") or "").lower() not in ("assistant", "bot", "model")
    ]
    if lang not in ("hi", "en", "both"):
        lang = "hi"
    ctx = None if is_guest_only else get_authorized_ai_context(actor["role"], actor["id"])
    own_adm = str(((ctx or {}).get("profile") or {}).get("admission_number") or "")
    blocked_msg = check_restricted_intent(query, actor_role=actor["role"], own_admission_no=own_adm)
    if not blocked_msg:
        for h in history:
            if h["role"] == "user":
                blocked_msg = check_restricted_intent(h["text"], actor_role=actor["role"], own_admission_no=own_adm)
                if blocked_msg:
                    break
    if blocked_msg:
        redacted_preview = re.sub(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b", "[REDACTED-ID]", query[:120])
        log_structured_event(
            "ai_cross_user_attempt_blocked" if actor["role"] == "student" else "ai_restricted_intent_blocked",
            actor["role"],
            actor["id"],
            {"query_preview": redacted_preview},
            level="warning",
        )
        return jsonify({"ok": True, "data": {"mode": "blocked", "blocked": True, "badge": "VidyaAI • Security Guard", "reply": blocked_msg, "actions": [], "sources": []}, "error": None})
    res = server_ai.answer_query(query, lang=lang, ctx=ctx, history=history, allow_paid_llm=(not is_guest_only))
    return jsonify({"ok": True, "data": res, "error": None})


@ai_bp.route("/api/admin/test-provider", methods=["POST"])
def api_ai_admin_test_provider() -> Any:
    """Admin-only diagnostic probe for configured AI provider & multi-source search."""
    actor = _resolve_ai_actor()
    if not actor or actor["role"] != "admin":
        return jsonify({"ok": False, "error": "Administrator authentication required."}), 403
    if is_rate_limited("ai_admin_probe", max_attempts=15, window_sec=120):
        return jsonify({"ok": False, "error": "Too many test probes. Please wait a moment."}), 429
    from app.modules.ai_assistant import ai_copilot_service as server_ai
    res = server_ai.test_ai_connection()
    return jsonify({"ok": True, "data": res, "error": None})


@ai_bp.route("/api/download-pack")
def api_ai_download_pack() -> Any:
    """Admin-only compatibility metadata endpoint for Live GK AI."""
    actor = _resolve_ai_actor()
    if not actor or actor["role"] != "admin":
        return jsonify({"ok": False, "error": "Administrator authentication required."}), 403
    from app.modules.ai_assistant import ai_copilot_service as server_ai
    return jsonify({"ok": True, "engine": server_ai.get_ai_engine_info(), "items": []})
