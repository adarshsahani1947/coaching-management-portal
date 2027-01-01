"""
Question Bank Management (`core/mocktest_engine/question_bank.py`)
Supports single-correct and multiple-correct MCQs, 4+ options, Hindi/English bilingual text,
math expressions, images, tags, subject/topic/chapter/difficulty metadata, CRUD, duplication,
and delete safeguards.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Any, Dict, List, Optional, Tuple

from exam_system.database.connection import (
    exam_db_transaction as db_transaction,
    get_exam_db_connection as get_db_connection,
)
from app.modules.examinations.engine import (
    VALID_DIFFICULTIES,
    VALID_QUESTION_TYPES,
    can_manage_resource,
    utc_now_iso,
)


def svg_to_safe_data_uri(raw_svg: Any) -> str:
    """Convert inline SVG markup into a safe base64 data URI for <img> rendering (strips scripts & event handlers)."""
    s = str(raw_svg or "").strip()
    if not s or "<svg" not in s.lower():
        return ""
    s = re.sub(r"<script\b[^>]*>.*?</script>", "", s, flags=re.I | re.S)
    s = re.sub(r"<foreignObject\b[^>]*>.*?</foreignObject>", "", s, flags=re.I | re.S)
    s = re.sub(r"\son[a-z]+\s*=\s*(['\"]).*?\1", "", s, flags=re.I | re.S)
    s = re.sub(r"\son[a-z]+\s*=\s*[^\s>]+", "", s, flags=re.I)
    s = re.sub(r"\b(?:xlink:)?href\s*=\s*(['\"])\s*(?:javascript:|https?:|//).*?\1", "", s, flags=re.I | re.S)
    s = re.sub(r"javascript\s*:", "", s, flags=re.I)
    # Ensure intrinsic width/height and preserveAspectRatio exist so Chromium <img> inside flex never collapses to 0px
    m_svg = re.search(r"<svg\b[^>]*>", s, flags=re.I)
    if m_svg:
        tag = m_svg.group(0)
        new_tag = tag
        if not re.search(r"\bpreserveAspectRatio\s*=", new_tag, flags=re.I):
            new_tag = new_tag[:-1] + ' preserveAspectRatio="xMidYMid meet">'
        has_w = bool(re.search(r"\swidth\s*=", new_tag, flags=re.I))
        has_h = bool(re.search(r"\sheight\s*=", new_tag, flags=re.I))
        if not (has_w and has_h):
            m_vb = re.search(r'viewBox\s*=\s*["\']?\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)', new_tag, flags=re.I)
            if m_vb:
                vw, vh = float(m_vb.group(1) or 120), float(m_vb.group(2) or 120)
                if vw > 0 and vh > 0:
                    scale = max(1.0, 180.0 / max(vw, vh))
                    iw, ih = int(round(vw * scale)), int(round(vh * scale))
                    attrs = ("" if has_w else f' width="{iw}"') + ("" if has_h else f' height="{ih}"')
                    new_tag = new_tag[:-1] + attrs + ">"
        if new_tag != tag:
            s = s[: m_svg.start()] + new_tag + s[m_svg.end() :]
    encoded = base64.b64encode(s.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


# Backwards-compatible alias for internal callers
_svg_to_safe_data_uri = svg_to_safe_data_uri


def normalize_option_key(raw_key: Any, idx: int = 1) -> str:
    """Normalize option keys to uppercase letters (A, B, C, D...); maps numeric 1..26 -> A..Z."""
    s = str(raw_key if raw_key is not None else "").strip().upper()
    s = s.strip("()[]{}.:- ")
    if s.isdigit():
        num = int(s)
        if 1 <= num <= 26:
            return chr(64 + num)
    if s:
        return s[:8]
    return chr(64 + idx) if 1 <= idx <= 26 else f"OPT{idx}"


def _resolve_media_or_svg(raw_url: Any, *svg_candidates: Any, persist_to_disk: bool = False) -> str:
    """Return a clean image URL/data URI, converting inline base64/SVG to `/exam-media/...` files when persisting."""
    from exam_system.services.media_storage import save_exam_media_if_inline

    u = str(raw_url or "").strip()
    resolved = ""
    if u:
        if u.lower().startswith("<svg"):
            resolved = svg_to_safe_data_uri(u)
        elif u.startswith(("/exam-media/", "/static/", "https://", "http://", "data:image/")):
            resolved = u
        else:
            resolved = ""
    else:
        for cand in svg_candidates:
            if cand and "<svg" in str(cand).lower():
                resolved = svg_to_safe_data_uri(cand)
                break
    if resolved and persist_to_disk:
        return save_exam_media_if_inline(resolved)
    return resolved


def _normalize_options(
    raw_options: List[Dict[str, Any]],
    q_type: str,
    *,
    persist_to_disk: bool = False,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    min_opts = 0 if q_type in ("numerical", "integer", "fill_blank") else (2 if q_type == "true_false" else 4)
    if min_opts == 0 and not raw_options:
        return [], None
    if not isinstance(raw_options, list) or len(raw_options) < min_opts:
        return [], f"At least {min_opts} answer options are required for {q_type}."
    normalized: List[Dict[str, Any]] = []
    seen_keys = set()
    correct_count = 0
    for idx, opt in enumerate(raw_options, start=1):
        if not isinstance(opt, dict):
            continue
        key = normalize_option_key(opt.get("option_key") or opt.get("key"), idx)
        if not key or key in seen_keys:
            key = chr(64 + idx) if idx <= 26 else f"OPT{idx}"
        seen_keys.add(key)
        text_en = str(opt.get("option_text_en") or opt.get("text_en") or opt.get("text") or "").strip()
        text_hi = str(opt.get("option_text_hi") or opt.get("text_hi") or "").strip()
        # Extract inline base64/SVG option diagrams to storage/exam_media when persisting to DB.
        img = _resolve_media_or_svg(
            opt.get("image_url") or opt.get("img"),
            opt.get("svg"),
            opt.get("figure_svg"),
            opt.get("diagram_svg"),
            opt.get("image_svg"),
            persist_to_disk=persist_to_disk,
        )
        if not text_en and not text_hi and not img:
            return [], f"Option {key} cannot be empty."
        is_corr = 1 if bool(opt.get("is_correct")) else 0
        correct_count += is_corr
        normalized.append({
            "option_key": key,
            "option_text_en": text_en,
            "option_text_hi": text_hi,
            "image_url": img,
            "is_correct": is_corr,
            "display_order": idx,
        })
    if len(normalized) < min_opts:
        return [], f"At least {min_opts} valid answer options are required."
    if min_opts > 0 and correct_count == 0:
        return [], "At least one option must be marked as correct."
    if q_type in ("single_mcq", "true_false", "match_following") and correct_count > 1:
        return [], "Single-correct question must have exactly one correct option."
    return normalized, None


def _parse_table_struct(raw: Any) -> Optional[Dict[str, Any]]:
    if not raw:
        return None
    parsed = raw
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
        except Exception:
            return None
    if isinstance(parsed, list):
        rows = [[str(c if c is not None else "").strip() for c in r] for r in parsed if isinstance(r, (list, tuple))]
        if not rows:
            return None
        # Plain 2D array => headerless reasoning grid/matrix (do NOT fabricate Column A / List I)
        return {"title": "", "headers": [], "hide_headers": True, "rows": rows}
    if isinstance(parsed, dict):
        rows = [
            [str(c if c is not None else "").strip() for c in r]
            for r in (parsed.get("rows") or [])
            if isinstance(r, (list, tuple))
        ]
        if not rows:
            return None
        hide_hdr = bool(parsed.get("hide_headers")) or (parsed.get("show_headers") is False)
        raw_hdrs = [] if hide_hdr else [str(h if h is not None else "").strip() for h in (parsed.get("headers") or [])]
        if not any(raw_hdrs):
            raw_hdrs = []
            hide_hdr = True
        return {"title": str(parsed.get("title") or "").strip(), "headers": raw_hdrs, "hide_headers": hide_hdr, "rows": rows}
    return None


def _sync_question_tables_and_figures(
    conn: Any,
    question_id: int,
    *,
    table_en_json: str = "",
    table_hi_json: str = "",
    tables: Optional[List[Dict[str, Any]]] = None,
    image_url: str = "",
    solution_image_url: str = "",
    options: Optional[List[Dict[str, Any]]] = None,
    figures: Optional[List[Dict[str, Any]]] = None,
    now_iso: str = "",
) -> None:
    """Persist structured tables, table rows, and figures into dedicated relational Exam DB tables."""
    ts = now_iso or utc_now_iso()
    conn.execute("DELETE FROM mock_question_tables WHERE question_id = ?", (int(question_id),))
    conn.execute("DELETE FROM mock_question_figures WHERE question_id = ?", (int(question_id),))

    tbl_entries: List[Tuple[str, Dict[str, Any]]] = []
    if isinstance(tables, list) and tables:
        for t in tables:
            if not isinstance(t, dict):
                continue
            lang = "hi" if str(t.get("lang") or "en").strip().lower() == "hi" else "en"
            st = _parse_table_struct(t)
            if st:
                tbl_entries.append((lang, st))
    else:
        for lang, raw in (("en", table_en_json), ("hi", table_hi_json)):
            st = _parse_table_struct(raw)
            if st:
                tbl_entries.append((lang, st))

    for ord_idx, (lang, st) in enumerate(tbl_entries, start=1):
        tcur = conn.execute(
            """
            INSERT INTO mock_question_tables (question_id, lang, title, headers_json, display_order, created_at_utc)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(question_id), lang, st.get("title", ""), json.dumps(st["headers"], ensure_ascii=False), ord_idx, ts),
        )
        tid = int(tcur.lastrowid)
        for r_idx, cells in enumerate(st["rows"]):
            conn.execute(
                "INSERT INTO mock_question_table_rows (table_id, row_index, cells_json) VALUES (?, ?, ?)",
                (tid, r_idx, json.dumps(cells, ensure_ascii=False)),
            )

    from exam_system.services.media_storage import mime_type_for_url, save_exam_media_if_inline

    fig_entries: List[Dict[str, Any]] = []
    if isinstance(figures, list) and figures:
        for f in figures:
            if not isinstance(f, dict):
                continue
            u = _resolve_media_or_svg(
                f.get("image_url") or f.get("data_uri") or f.get("url"),
                f.get("svg"),
                f.get("figure_svg"),
                f.get("diagram_svg"),
                f.get("image_svg"),
                persist_to_disk=True,
            )
            if not u:
                continue
            fig_entries.append({
                "role": str(f.get("figure_role") or f.get("role") or "question").strip().lower(),
                "option_key": normalize_option_key(f.get("option_key"), 0) if f.get("option_key") else "",
                "caption_en": str(f.get("caption_en") or f.get("caption") or "").strip(),
                "caption_hi": str(f.get("caption_hi") or "").strip(),
                "image_url": u,
            })
    image_url = save_exam_media_if_inline(image_url)
    solution_image_url = save_exam_media_if_inline(solution_image_url)
    if image_url and not any(f["role"] == "question" and f["image_url"] == image_url for f in fig_entries):
        fig_entries.insert(0, {"role": "question", "option_key": "", "caption_en": "", "caption_hi": "", "image_url": image_url})
    if solution_image_url and not any(f["role"] == "solution" and f["image_url"] == solution_image_url for f in fig_entries):
        fig_entries.append({"role": "solution", "option_key": "", "caption_en": "", "caption_hi": "", "image_url": solution_image_url})
    for o in (options or []):
        ou = save_exam_media_if_inline(o.get("image_url") or "")
        ok = str(o.get("option_key") or "").strip().upper()
        if ou and not any(f["role"] == "option" and f["option_key"] == ok and f["image_url"] == ou for f in fig_entries):
            fig_entries.append({"role": "option", "option_key": ok, "caption_en": "", "caption_hi": "", "image_url": ou})

    for ord_idx, f in enumerate(fig_entries, start=1):
        u = save_exam_media_if_inline(f["image_url"])
        mime = mime_type_for_url(u)
        conn.execute(
            """
            INSERT INTO mock_question_figures (
                question_id, figure_role, option_key, caption_en, caption_hi, mime_type, image_url, display_order, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (int(question_id), f["role"], f["option_key"], f["caption_en"], f["caption_hi"], mime, u, ord_idx, ts),
        )


def hydrate_questions_media(conn: Any, q_by_id: Dict[int, Dict[str, Any]], *, include_solution_figures: bool = True) -> None:
    """Hydrate `tables` and `figures` strictly from relational Exam DB tables and sync derived JSON/URL fields."""
    qids = [int(qid) for qid in q_by_id.keys()]
    if not qids:
        return
    for qd in q_by_id.values():
        qd["tables"] = []
        qd["figures"] = []
    ph = ",".join("?" for _ in qids)
    tbl_rows = conn.execute(
        f"SELECT * FROM mock_question_tables WHERE question_id IN ({ph}) ORDER BY display_order ASC, id ASC",
        qids,
    ).fetchall()
    tbl_map: Dict[int, Dict[str, Any]] = {}
    tids: List[int] = []
    for tr in tbl_rows:
        td = dict(tr)
        tid = int(td["id"])
        tids.append(tid)
        try:
            hdrs = json.loads(td.get("headers_json") or "[]")
        except Exception:
            hdrs = []
        tbl_obj = {
            "id": tid,
            "question_id": int(td["question_id"]),
            "lang": str(td.get("lang") or "en"),
            "title": str(td.get("title") or ""),
            "headers": hdrs if isinstance(hdrs, list) else [],
            "rows": [],
        }
        tbl_map[tid] = tbl_obj
        parent = q_by_id.get(int(td["question_id"]))
        if parent is not None:
            parent["tables"].append(tbl_obj)

    if tids:
        tph = ",".join("?" for _ in tids)
        for rr in conn.execute(
            f"SELECT table_id, cells_json FROM mock_question_table_rows WHERE table_id IN ({tph}) ORDER BY row_index ASC, id ASC",
            tids,
        ).fetchall():
            t_obj = tbl_map.get(int(rr["table_id"]))
            if t_obj is not None:
                try:
                    cells = json.loads(rr["cells_json"] or "[]")
                except Exception:
                    cells = []
                if isinstance(cells, list):
                    t_obj["rows"].append(cells)

    for fr in conn.execute(
        f"SELECT * FROM mock_question_figures WHERE question_id IN ({ph}) ORDER BY display_order ASC, id ASC",  # nosec B608
        qids,
    ).fetchall():
        fd = dict(fr)
        fig_role = str(fd.get("figure_role") or "question").strip().lower()
        if not include_solution_figures and fig_role in ("solution", "explanation"):
            continue
        parent = q_by_id.get(int(fd["question_id"]))
        if parent is not None:
            cap_en = str(fd.get("caption_en") or "")
            cap_hi = str(fd.get("caption_hi") or "")
            parent["figures"].append({
                "id": int(fd["id"]),
                "figure_role": fig_role,
                "option_key": str(fd.get("option_key") or "").strip().upper(),
                "caption": cap_en or cap_hi,
                "caption_en": cap_en,
                "caption_hi": cap_hi,
                "mime_type": str(fd.get("mime_type") or ""),
                "image_url": str(fd.get("image_url") or ""),
            })

    for qd in q_by_id.values():
        qd.setdefault("direction_text_en", "")
        qd.setdefault("direction_text_hi", "")
        qd.setdefault("passage_text_hi", "")
        en_t = next((t for t in qd["tables"] if t["lang"] == "en"), None)
        hi_t = next((t for t in qd["tables"] if t["lang"] == "hi"), None)
        if en_t and en_t["rows"]:
            en_hdr = en_t["headers"] if any(str(h or "").strip() for h in (en_t["headers"] or [])) else []
            en_payload: Dict[str, Any] = {"headers": en_hdr, "hide_headers": not bool(en_hdr), "rows": en_t["rows"]}
            if en_t.get("title"):
                en_payload["title"] = en_t["title"]
            qd["table_en_json"] = json.dumps(en_payload, ensure_ascii=False)
        if hi_t and hi_t["rows"]:
            hi_hdr = hi_t["headers"] if any(str(h or "").strip() for h in (hi_t["headers"] or [])) else []
            hi_payload: Dict[str, Any] = {"headers": hi_hdr, "hide_headers": not bool(hi_hdr), "rows": hi_t["rows"]}
            if hi_t.get("title"):
                hi_payload["title"] = hi_t["title"]
            qd["table_hi_json"] = json.dumps(hi_payload, ensure_ascii=False)
        q_fig = next((f for f in qd["figures"] if f["figure_role"] == "question" and f["image_url"]), None)
        if q_fig:
            qd["image_url"] = q_fig["image_url"]
        if include_solution_figures:
            s_fig = next((f for f in qd["figures"] if f["figure_role"] in ("solution", "explanation") and f["image_url"]), None)
            if s_fig:
                qd["solution_image_url"] = s_fig["image_url"]
        # Back-sync option-role relational figures onto matching options when image_url is blank
        opt_figs_by_key: Dict[str, str] = {}
        for f in qd["figures"]:
            if f["figure_role"] == "option" and f.get("option_key") and f.get("image_url"):
                opt_figs_by_key.setdefault(str(f["option_key"]).upper(), str(f["image_url"]))
        if opt_figs_by_key and isinstance(qd.get("options"), list):
            for opt in qd["options"]:
                ok = str(opt.get("option_key") or "").strip().upper()
                if not str(opt.get("image_url") or "").strip() and ok in opt_figs_by_key:
                    opt["image_url"] = opt_figs_by_key[ok]


def insert_question_in_conn(
    conn: Any,
    data: Dict[str, Any],
    actor_role: str,
    actor_id: int,
    now_iso: Optional[str] = None,
) -> Tuple[Optional[int], Optional[str]]:
    """Validate and insert a single question (options, tags, tables, figures) inside an existing transaction."""
    q_type = str(data.get("question_type") or "single_mcq").strip().lower()
    if q_type not in VALID_QUESTION_TYPES:
        return None, f"Invalid question_type '{q_type}'. Must be 'single_mcq' or 'multi_mcq'."
    text_en = str(data.get("question_text_en") or data.get("question_text") or "").strip()
    text_hi = str(data.get("question_text_hi") or "").strip()
    direction_en = str(data.get("direction_text_en") or "").strip()
    direction_hi = str(data.get("direction_text_hi") or "").strip()
    image_url = _resolve_media_or_svg(
        data.get("image_url") or data.get("img"),
        data.get("svg"),
        data.get("figure_svg"),
        data.get("diagram_svg"),
        data.get("image_svg"),
        persist_to_disk=True,
    )
    if not text_en and not text_hi and not image_url:
        return None, "Question text (English or Hindi) is required."

    options, opt_err = _normalize_options(data.get("options") or [], q_type, persist_to_disk=True)
    if opt_err:
        return None, opt_err

    subject = str(data.get("subject") or "General").strip()[:100] or "General"
    topic = str(data.get("topic") or "").strip()[:120]
    chapter = str(data.get("chapter") or "").strip()[:120]
    difficulty = str(data.get("difficulty") or "medium").strip().lower()
    if difficulty not in VALID_DIFFICULTIES:
        difficulty = "medium"
    pos_marks = max(0.0, min(100.0, float(data.get("pos_marks") if data.get("pos_marks") is not None else 4.0)))
    neg_marks = max(0.0, min(100.0, float(data.get("neg_marks") if data.get("neg_marks") is not None else 1.0)))
    explanation_en = str(data.get("explanation_en") or data.get("explanation") or "").strip()
    explanation_hi = str(data.get("explanation_hi") or "").strip()
    solution_image_url = _resolve_media_or_svg(
        data.get("solution_image_url") or data.get("sol_img"),
        data.get("solution_svg"),
        persist_to_disk=True,
    )
    passage_text = str(data.get("passage_text") or "").strip()
    passage_text_hi = str(data.get("passage_text_hi") or "").strip()
    if not passage_text and data.get("passage_en"):
        p_en = str(data.get("passage_en") or "").strip()
        p_hi = str(data.get("passage_hi") or passage_text_hi or "").strip()
        passage_text = f"{p_en} ||| {p_hi}" if (p_en and p_hi) else (p_en or p_hi)
        if p_hi and not passage_text_hi:
            passage_text_hi = p_hi
    elif not passage_text_hi and " ||| " in passage_text:
        passage_text_hi = passage_text.split(" ||| ", 1)[1].strip()
    table_en_json = str(data.get("table_en_json") or "").strip()
    table_hi_json = str(data.get("table_hi_json") or "").strip()
    assertion_text = str(data.get("assertion_text") or "").strip()
    reason_text = str(data.get("reason_text") or "").strip()
    match_pairs_json = str(data.get("match_pairs_json") or "").strip()
    numeric_answer = str(data.get("numeric_answer") or "").strip()
    numeric_tolerance = float(data.get("numeric_tolerance") or 0.0)
    math_enabled = 1 if bool(data.get("math_enabled")) else 0
    status = str(data.get("status") or "published").strip().lower()
    if status not in ("draft", "published", "archived"):
        status = "published"
    tags = [str(t).strip()[:60] for t in (data.get("tags") or []) if str(t).strip()]

    now = now_iso or utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO mock_questions (
            question_type, question_text_en, question_text_hi,
            direction_text_en, direction_text_hi,
            explanation_en, explanation_hi, subject, topic, chapter,
            difficulty, pos_marks, neg_marks, image_url, solution_image_url,
            passage_text, passage_text_hi, table_en_json, table_hi_json, assertion_text,
            reason_text, match_pairs_json, numeric_answer, numeric_tolerance,
            math_enabled, status, created_by_role, created_by_id,
            created_at_utc, updated_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            q_type, text_en, text_hi,
            direction_en, direction_hi,
            explanation_en, explanation_hi,
            subject, topic, chapter, difficulty, pos_marks, neg_marks,
            image_url, solution_image_url, passage_text, passage_text_hi, table_en_json,
            table_hi_json, assertion_text, reason_text, match_pairs_json,
            numeric_answer, numeric_tolerance, math_enabled, status,
            actor_role, int(actor_id), now, now,
        ),
    )
    qid = int(cur.lastrowid)
    for opt in options:
        conn.execute(
            """
            INSERT INTO mock_question_options (
                question_id, option_key, option_text_en, option_text_hi,
                image_url, is_correct, display_order
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                qid, opt["option_key"], opt["option_text_en"], opt["option_text_hi"],
                opt["image_url"], opt["is_correct"], opt["display_order"],
            ),
        )
    for tag in sorted(set(tags)):
        conn.execute(
            "INSERT OR IGNORE INTO mock_question_tags (question_id, tag_name) VALUES (?, ?)",
            (qid, tag),
        )
    _sync_question_tables_and_figures(
        conn,
        qid,
        table_en_json=table_en_json,
        table_hi_json=table_hi_json,
        tables=data.get("tables"),
        image_url=image_url,
        solution_image_url=solution_image_url,
        options=options,
        figures=data.get("figures"),
        now_iso=now,
    )
    return qid, None


def create_question(data: Dict[str, Any], actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    with db_transaction() as conn:
        qid, err = insert_question_in_conn(conn, data, actor_role, actor_id)
        if err or not qid:
            return None, err or "Failed to create question."
    return get_question(qid, include_answers=True), None


def get_question(question_id: int, include_answers: bool = False) -> Optional[Dict[str, Any]]:
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT * FROM mock_questions WHERE id = ?", (int(question_id),)).fetchone()
        if not row:
            return None
        q = dict(row)
        opts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM mock_question_options WHERE question_id = ? ORDER BY display_order ASC, id ASC",
                (int(question_id),),
            ).fetchall()
        ]
        tags = [
            str(r["tag_name"])
            for r in conn.execute(
                "SELECT tag_name FROM mock_question_tags WHERE question_id = ? ORDER BY tag_name ASC",
                (int(question_id),),
            ).fetchall()
        ]
        if not include_answers:
            q.pop("explanation_en", None)
            q.pop("explanation_hi", None)
            for o in opts:
                o.pop("is_correct", None)
        else:
            q["correct_options"] = [o["option_key"] for o in opts if int(o.get("is_correct") or 0) == 1]
        q["options"] = opts
        q["tags"] = tags
        hydrate_questions_media(conn, {int(question_id): q}, include_solution_figures=include_answers)
        return q
    finally:
        conn.close()


def update_question(question_id: int, data: Dict[str, Any], actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    existing = get_question(question_id, include_answers=True)
    if not existing:
        return None, "Question not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return None, "You do not have permission to edit this question."

    q_type = str(data.get("question_type") or existing["question_type"]).strip().lower()
    if q_type not in VALID_QUESTION_TYPES:
        return None, f"Invalid question_type '{q_type}'."
    text_en = str(data.get("question_text_en") if "question_text_en" in data else existing["question_text_en"]).strip()
    text_hi = str(data.get("question_text_hi") if "question_text_hi" in data else existing["question_text_hi"]).strip()
    eff_img = _resolve_media_or_svg(
        data.get("image_url") if "image_url" in data else existing.get("image_url", ""),
        data.get("svg"),
        data.get("figure_svg"),
        data.get("diagram_svg"),
        data.get("image_svg"),
        persist_to_disk=True,
    )
    eff_simg = _resolve_media_or_svg(
        data.get("solution_image_url") if "solution_image_url" in data else existing.get("solution_image_url", ""),
        data.get("solution_svg"),
        persist_to_disk=True,
    )
    if not text_en and not text_hi and not eff_img:
        return None, "Question text (English or Hindi) is required."

    options = None
    if "options" in data and data["options"] is not None:
        options, opt_err = _normalize_options(data["options"], q_type, persist_to_disk=True)
        if opt_err:
            return None, opt_err

    now = utc_now_iso()
    eff_direction_en = str(data.get("direction_text_en") if "direction_text_en" in data else existing.get("direction_text_en", "")).strip()
    eff_direction_hi = str(data.get("direction_text_hi") if "direction_text_hi" in data else existing.get("direction_text_hi", "")).strip()
    eff_passage = str(data.get("passage_text") if "passage_text" in data else existing.get("passage_text", "")).strip()
    eff_passage_hi = str(data.get("passage_text_hi") if "passage_text_hi" in data else existing.get("passage_text_hi", "")).strip()
    with db_transaction() as conn:
        conn.execute(
            """
            UPDATE mock_questions SET
                question_type = ?, question_text_en = ?, question_text_hi = ?,
                direction_text_en = ?, direction_text_hi = ?,
                explanation_en = ?, explanation_hi = ?, subject = ?, topic = ?,
                chapter = ?, difficulty = ?, pos_marks = ?, neg_marks = ?,
                image_url = ?, solution_image_url = ?, passage_text = ?, passage_text_hi = ?,
                table_en_json = ?, table_hi_json = ?, assertion_text = ?,
                reason_text = ?, match_pairs_json = ?, numeric_answer = ?,
                numeric_tolerance = ?, math_enabled = ?, status = ?, updated_at_utc = ?
            WHERE id = ?
            """,
            (
                q_type,
                text_en,
                text_hi,
                eff_direction_en,
                eff_direction_hi,
                str(data.get("explanation_en") if "explanation_en" in data else existing["explanation_en"]).strip(),
                str(data.get("explanation_hi") if "explanation_hi" in data else existing["explanation_hi"]).strip(),
                str(data.get("subject") or existing["subject"]).strip()[:100],
                str(data.get("topic") if "topic" in data else existing["topic"]).strip()[:120],
                str(data.get("chapter") if "chapter" in data else existing["chapter"]).strip()[:120],
                str(data.get("difficulty") or existing["difficulty"]).strip().lower(),
                max(0.0, min(100.0, float(data.get("pos_marks") if data.get("pos_marks") is not None else existing["pos_marks"]))),
                max(0.0, min(100.0, float(data.get("neg_marks") if data.get("neg_marks") is not None else existing["neg_marks"]))),
                eff_img,
                eff_simg,
                eff_passage,
                eff_passage_hi,
                str(data.get("table_en_json") if "table_en_json" in data else existing.get("table_en_json", "")).strip(),
                str(data.get("table_hi_json") if "table_hi_json" in data else existing.get("table_hi_json", "")).strip(),
                str(data.get("assertion_text") if "assertion_text" in data else existing.get("assertion_text", "")).strip(),
                str(data.get("reason_text") if "reason_text" in data else existing.get("reason_text", "")).strip(),
                str(data.get("match_pairs_json") if "match_pairs_json" in data else existing.get("match_pairs_json", "")).strip(),
                str(data.get("numeric_answer") if "numeric_answer" in data else existing.get("numeric_answer", "")).strip(),
                float(data.get("numeric_tolerance") if "numeric_tolerance" in data else (existing.get("numeric_tolerance") or 0.0)),
                1 if bool(data.get("math_enabled") if "math_enabled" in data else existing["math_enabled"]) else 0,
                str(data.get("status") or existing["status"]).strip().lower(),
                now,
                int(question_id),
            ),
        )
        if options is not None:
            conn.execute("DELETE FROM mock_question_options WHERE question_id = ?", (int(question_id),))
            for opt in options:
                conn.execute(
                    """
                    INSERT INTO mock_question_options (
                        question_id, option_key, option_text_en, option_text_hi,
                        image_url, is_correct, display_order
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(question_id), opt["option_key"], opt["option_text_en"], opt["option_text_hi"],
                        opt["image_url"], opt["is_correct"], opt["display_order"],
                    ),
                )
        if "tags" in data and data["tags"] is not None:
            conn.execute("DELETE FROM mock_question_tags WHERE question_id = ?", (int(question_id),))
            for tag in sorted({str(t).strip()[:60] for t in data["tags"] if str(t).strip()}):
                conn.execute(
                    "INSERT OR IGNORE INTO mock_question_tags (question_id, tag_name) VALUES (?, ?)",
                    (int(question_id), tag),
                )
        eff_t_en = str(data.get("table_en_json") if "table_en_json" in data else existing.get("table_en_json", "")).strip()
        eff_t_hi = str(data.get("table_hi_json") if "table_hi_json" in data else existing.get("table_hi_json", "")).strip()
        eff_opts = options if options is not None else existing.get("options")
        eff_figs = data["figures"] if "figures" in data else existing.get("figures")
        _sync_question_tables_and_figures(
            conn,
            int(question_id),
            table_en_json=eff_t_en,
            table_hi_json=eff_t_hi,
            tables=data.get("tables"),
            image_url=eff_img,
            solution_image_url=eff_simg,
            options=eff_opts,
            figures=eff_figs,
            now_iso=now,
        )
        # Keep linked mock test totals synchronized if question marks changed
        linked_tids = conn.execute(
            "SELECT DISTINCT test_id FROM mock_test_questions WHERE question_id = ?",
            (int(question_id),),
        ).fetchall()
        for lt in linked_tids:
            tid_val = int(lt[0])
            sum_row = conn.execute(
                """
                SELECT COUNT(*), COALESCE(SUM(COALESCE(mtq.pos_marks_override, mq.pos_marks, mt.default_pos_marks)), 0)
                FROM mock_test_questions mtq
                JOIN mock_questions mq ON mq.id = mtq.question_id
                JOIN mock_tests mt ON mt.id = mtq.test_id
                WHERE mtq.test_id = ?
                """,
                (tid_val,),
            ).fetchone()
            if sum_row:
                conn.execute(
                    "UPDATE mock_tests SET total_questions = ?, total_marks = ?, updated_at_utc = ? WHERE id = ?",
                    (int(sum_row[0] or 0), round(float(sum_row[1] or 0.0), 2), now, tid_val),
                )
    return get_question(question_id, include_answers=True), None


def delete_question(question_id: int, actor_role: str, actor_id: int, force_archive: bool = True) -> Tuple[bool, str]:
    """Delete a question with safeguard: if attached to any mock test, archive instead of breaking tests."""
    existing = get_question(question_id, include_answers=True)
    if not existing:
        return False, "Question not found."
    if not can_manage_resource(actor_role, actor_id, existing["created_by_role"], existing["created_by_id"]):
        return False, "You do not have permission to delete this question."

    with db_transaction() as conn:
        ref_count = int(
            conn.execute("SELECT COUNT(*) FROM mock_test_questions WHERE question_id = ?", (int(question_id),)).fetchone()[0]
        )
        if ref_count > 0:
            if force_archive:
                conn.execute(
                    "UPDATE mock_questions SET status = 'archived', updated_at_utc = ? WHERE id = ?",
                    (utc_now_iso(), int(question_id)),
                )
                return True, f"Question is used in {ref_count} test(s) and was archived safely instead of hard-deleted."
            return False, f"Cannot delete: question is linked to {ref_count} test(s)."
        conn.execute("DELETE FROM mock_questions WHERE id = ?", (int(question_id),))
    return True, "Question deleted."


def duplicate_question(question_id: int, actor_role: str, actor_id: int) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    existing = get_question(question_id, include_answers=True)
    if not existing:
        return None, "Question not found."
    if not can_manage_resource(actor_role, actor_id, existing.get("created_by_role", "admin"), existing.get("created_by_id")):
        return None, "You do not have permission to duplicate this question."
    payload = {
        "question_type": existing["question_type"],
        "question_text_en": (existing["question_text_en"] + " (Copy)").strip() if existing["question_text_en"] else "",
        "question_text_hi": existing["question_text_hi"],
        "direction_text_en": existing.get("direction_text_en", ""),
        "direction_text_hi": existing.get("direction_text_hi", ""),
        "explanation_en": existing["explanation_en"],
        "explanation_hi": existing["explanation_hi"],
        "subject": existing["subject"],
        "topic": existing["topic"],
        "chapter": existing["chapter"],
        "difficulty": existing["difficulty"],
        "pos_marks": existing["pos_marks"],
        "neg_marks": existing["neg_marks"],
        "image_url": existing["image_url"],
        "solution_image_url": existing.get("solution_image_url", ""),
        "passage_text": existing.get("passage_text", ""),
        "passage_text_hi": existing.get("passage_text_hi", ""),
        "table_en_json": existing.get("table_en_json", ""),
        "table_hi_json": existing.get("table_hi_json", ""),
        "assertion_text": existing.get("assertion_text", ""),
        "reason_text": existing.get("reason_text", ""),
        "match_pairs_json": existing.get("match_pairs_json", ""),
        "numeric_answer": existing.get("numeric_answer", ""),
        "numeric_tolerance": existing.get("numeric_tolerance", 0.0),
        "math_enabled": bool(existing["math_enabled"]),
        "status": "draft",
        "options": existing["options"],
        "tags": existing["tags"],
        "figures": existing.get("figures"),
    }
    return create_question(payload, actor_role, actor_id)


def list_questions(
    *,
    subject: str = "",
    topic: str = "",
    chapter: str = "",
    difficulty: str = "",
    status: str = "",
    tag: str = "",
    search: str = "",
    owner_role: str = "",
    owner_id: Optional[int] = None,
    page: int = 1,
    per_page: int = 20,
    include_answers: bool = False,
) -> Dict[str, Any]:
    page = max(1, int(page or 1))
    per_page = max(1, min(100, int(per_page or 20)))
    where: List[str] = ["1=1"]
    params: List[Any] = []
    if subject:
        where.append("LOWER(q.subject) = LOWER(?)")
        params.append(subject.strip())
    if topic:
        where.append("LOWER(q.topic) LIKE LOWER(?)")
        params.append(f"%{topic.strip()}%")
    if chapter:
        where.append("LOWER(q.chapter) LIKE LOWER(?)")
        params.append(f"%{chapter.strip()}%")
    if difficulty and difficulty.lower() in VALID_DIFFICULTIES:
        where.append("LOWER(q.difficulty) = ?")
        params.append(difficulty.lower())
    if status:
        where.append("LOWER(q.status) = LOWER(?)")
        params.append(status.strip())
    else:
        where.append("q.status != 'archived'")
    if owner_role and owner_id is not None:
        where.append("q.created_by_role = ? AND q.created_by_id = ?")
        params.extend([owner_role, int(owner_id)])
    if tag:
        where.append("EXISTS (SELECT 1 FROM mock_question_tags t WHERE t.question_id = q.id AND LOWER(t.tag_name) = LOWER(?))")
        params.append(tag.strip())
    if search:
        where.append("(q.question_text_en LIKE ? OR q.question_text_hi LIKE ? OR q.subject LIKE ? OR q.topic LIKE ?)")
        like = f"%{search.strip()}%"
        params.extend([like, like, like, like])

    where_sql = " AND ".join(where)
    from app.services.portal_helpers import ALLOWED_PER_PAGE_OPTIONS, _typo_match_score, build_page_numbers

    conn = get_db_connection()
    try:
        total = int(conn.execute(f"SELECT COUNT(*) FROM mock_questions q WHERE {where_sql}", params).fetchone()[0])
        offset = (page - 1) * per_page
        rows = conn.execute(
            f"SELECT q.id FROM mock_questions q WHERE {where_sql} ORDER BY q.id DESC LIMIT ? OFFSET ?",
            (*params, per_page, offset),
        ).fetchall()

        # Typo-tolerant fallback when exact SQL LIKE returns 0 hits for a search query
        if search and total == 0:
            base_where = " AND ".join(where[:-1]) if len(where) > 1 else "1=1"
            base_params = params[:-4]
            cand_rows = conn.execute(
                f"SELECT q.id, q.question_text_en, q.question_text_hi, q.subject, q.topic, q.chapter FROM mock_questions q WHERE {base_where} ORDER BY q.id DESC LIMIT 600",
                base_params,
            ).fetchall()
            q_norm = search.strip().lower()
            q_tokens = [t for t in q_norm.split() if t]
            scored = []
            for cr in cand_rows:
                sc = _typo_match_score(
                    q_norm,
                    q_tokens,
                    [str(cr["question_text_en"] or ""), str(cr["question_text_hi"] or ""), str(cr["subject"] or ""), str(cr["topic"] or ""), str(cr["chapter"] or "")],
                )
                if sc > 0:
                    scored.append((sc, int(cr["id"])))
            scored.sort(key=lambda x: (-x[0], -x[1]))
            total = len(scored)
            page_ids = [qid for _, qid in scored[offset : offset + per_page]]
            rows = [{"id": qid} for qid in page_ids]
        ordered_ids = [int(r["id"]) for r in rows]
        items: List[Dict[str, Any]] = []
        if ordered_ids:
            ph = ",".join("?" for _ in ordered_ids)
            q_by_id: Dict[int, Dict[str, Any]] = {}
            for qr in conn.execute(f"SELECT * FROM mock_questions WHERE id IN ({ph})", ordered_ids).fetchall():  # nosec B608
                qd = dict(qr)
                qd["options"] = []
                qd["tags"] = []
                q_by_id[int(qd["id"])] = qd
            for op in conn.execute(
                f"SELECT * FROM mock_question_options WHERE question_id IN ({ph}) ORDER BY display_order ASC, id ASC",  # nosec B608
                ordered_ids,
            ).fetchall():
                od = dict(op)
                parent_q = q_by_id.get(int(od["question_id"]))
                if parent_q is not None:
                    parent_q["options"].append(od)
            for tg in conn.execute(
                f"SELECT question_id, tag_name FROM mock_question_tags WHERE question_id IN ({ph}) ORDER BY tag_name ASC",  # nosec B608
                ordered_ids,
            ).fetchall():
                parent_q = q_by_id.get(int(tg["question_id"]))
                if parent_q is not None:
                    parent_q["tags"].append(str(tg["tag_name"]))
            for qd in q_by_id.values():
                if not include_answers:
                    qd.pop("explanation_en", None)
                    qd.pop("explanation_hi", None)
                    for o in qd["options"]:
                        o.pop("is_correct", None)
                else:
                    qd["correct_options"] = [o["option_key"] for o in qd["options"] if int(o.get("is_correct") or 0) == 1]
            hydrate_questions_media(conn, q_by_id, include_solution_figures=include_answers)
            items = [q_by_id[qid] for qid in ordered_ids if qid in q_by_id]
    finally:
        conn.close()

    total_pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, total_pages)
    return {
        "items": items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "per_page_options": list(ALLOWED_PER_PAGE_OPTIONS),
        "total_pages": total_pages,
        "has_prev": page > 1,
        "has_next": page < total_pages,
        "page_numbers": build_page_numbers(page, total_pages),
        "start_index": (offset + 1) if total > 0 else 0,
        "end_index": min(total, offset + len(items)),
        "search_id": "",
        "from_cache": False,
    }
