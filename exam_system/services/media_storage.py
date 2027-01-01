"""
External File Storage for Examination Media (`exam_system/services/media_storage.py`).

Extracts inline base64 data URIs (`data:image/...;base64,...`) and inline `<svg>`
diagrams out of SQLite (`as_exams.sqlite3`) and saves them as content-addressed
(SHA-256 deduplicated) files under `storage/exam_media/` served via `/exam-media/<file>`.

Benefits:
  - Keeps `storage/as_exams.sqlite3` tiny, fast, and cheap to back up.
  - Content-addressed filenames (`<sha256[:32]>.<ext>`) automatically deduplicate
    identical images across questions, options, figures, and attempt snapshots.
  - Strict MIME + magic-byte validation for rasters and full script/event stripping
    for SVGs prevent XSS or invalid uploads.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import urllib.parse
from typing import Any, Dict, Optional, Tuple

EXAM_MEDIA_URL_PREFIX = "/exam-media/"
MAX_EXAM_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MB per image safeguard

_DEFAULT_EXAM_DB_PATH = os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "storage", "as_exams.sqlite3")
)

_DATA_URI_RE = re.compile(
    r"^data:image/(png|jpeg|jpg|webp|gif|svg\+xml)(?:;charset=[^;,]+)?(;base64)?,(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_SAFE_FILENAME_RE = re.compile(r"^[a-f0-9]{16,64}\.(png|jpg|jpeg|webp|gif|svg)$", re.IGNORECASE)

_EXT_TO_MIME: Dict[str, str] = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "svg": "image/svg+xml",
}


def get_default_exam_db_path() -> str:
    """Resolve exam SQLite path without importing app/Flask (avoids circular imports in standalone scripts)."""
    raw = (os.environ.get("EXAM_DB_PATH") or "").strip()
    return os.path.abspath(raw) if raw else _DEFAULT_EXAM_DB_PATH


def get_exam_media_dir(db_path: Optional[str] = None) -> str:
    """
    Resolve active exam media directory:
      1. Explicit env `EXAM_MEDIA_DIR` if set.
      2. Sibling `exam_media/` directory next to `db_path` (or active `EXAM_DB_PATH`).
         In standard deployments this resolves to `<BASE_DIR>/storage/exam_media`.
    """
    env_dir = (os.environ.get("EXAM_MEDIA_DIR") or "").strip()
    if env_dir and not db_path:
        target = os.path.abspath(env_dir)
    else:
        eff_db = os.path.abspath(db_path or get_default_exam_db_path())
        target = os.path.join(os.path.dirname(eff_db), "exam_media")
    os.makedirs(target, exist_ok=True)
    return target


def mime_type_for_url(url: str) -> str:
    """Return canonical image MIME type from a URL or data URI."""
    u = str(url or "").strip()
    if u.startswith("data:") and ";" in u:
        return u[5 : u.index(";")].lower()
    base = u.split("?", 1)[0].split("#", 1)[0]
    ext = base.rsplit(".", 1)[-1].lower() if "." in base else ""
    return _EXT_TO_MIME.get(ext, "")


def is_safe_exam_media_filename(filename: str) -> bool:
    return bool(_SAFE_FILENAME_RE.match(str(filename or "").strip()))


def sanitize_svg_markup(raw_svg: Any) -> str:
    """Sanitize inline SVG markup (strips scripts, foreignObject, event handlers, external hrefs)."""
    s = str(raw_svg or "").strip()
    if not s or "<svg" not in s.lower():
        return ""
    s = re.sub(r"<script\b[^>]*>.*?</script>", "", s, flags=re.I | re.S)
    s = re.sub(r"<foreignObject\b[^>]*>.*?</foreignObject>", "", s, flags=re.I | re.S)
    s = re.sub(r"\son[a-z]+\s*=\s*(['\"]).*?\1", "", s, flags=re.I | re.S)
    s = re.sub(r"\son[a-z]+\s*=\s*[^\s>]+", "", s, flags=re.I)
    s = re.sub(r"\b(?:xlink:)?href\s*=\s*(['\"])\s*(?:javascript:|https?:|//).*?\1", "", s, flags=re.I | re.S)
    s = re.sub(r"javascript\s*:", "", s, flags=re.I)

    m_svg = re.search(r"<svg\b[^>]*>", s, flags=re.I)
    if m_svg:
        tag = m_svg.group(0)
        new_tag = tag
        if not re.search(r"\bxmlns\s*=", new_tag, flags=re.I):
            new_tag = new_tag[:-1] + ' xmlns="http://www.w3.org/2000/svg">'
        if not re.search(r"\bpreserveAspectRatio\s*=", new_tag, flags=re.I):
            new_tag = new_tag[:-1] + ' preserveAspectRatio="xMidYMid meet">'
        has_w = bool(re.search(r"\swidth\s*=", new_tag, flags=re.I))
        has_h = bool(re.search(r"\sheight\s*=", new_tag, flags=re.I))
        if not (has_w and has_h):
            m_vb = re.search(
                r'viewBox\s*=\s*["\']?\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)',
                new_tag,
                flags=re.I,
            )
            if m_vb:
                vw, vh = float(m_vb.group(1) or 120), float(m_vb.group(2) or 120)
                if vw > 0 and vh > 0:
                    scale = max(1.0, 180.0 / max(vw, vh))
                    iw, ih = int(round(vw * scale)), int(round(vh * scale))
                    attrs = ("" if has_w else f' width="{iw}"') + ("" if has_h else f' height="{ih}"')
                    new_tag = new_tag[:-1] + attrs + ">"
        if new_tag != tag:
            s = s[: m_svg.start()] + new_tag + s[m_svg.end() :]
    return s


def _validate_raster_magic(ext: str, raw: bytes) -> bool:
    if len(raw) < 12:
        return False
    if ext == "png":
        return raw.startswith(b"\x89PNG\r\n\x1a\n")
    if ext == "jpg":
        return raw.startswith(b"\xff\xd8\xff")
    if ext == "gif":
        return raw.startswith((b"GIF87a", b"GIF89a"))
    if ext == "webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return False


def _decode_inline_image(raw_value: str) -> Optional[Tuple[str, bytes]]:
    """
    Decode an inline `data:image/...` URI or raw `<svg>...</svg>` string into `(ext, bytes)`.
    Returns None if the string is not an inline image or fails validation.
    """
    s = str(raw_value or "").strip()
    if not s:
        return None

    # Raw inline SVG markup
    if s.lower().startswith("<svg") and "</svg>" in s.lower():
        clean_svg = sanitize_svg_markup(s)
        if not clean_svg:
            return None
        payload = clean_svg.encode("utf-8")
        if len(payload) > MAX_EXAM_IMAGE_BYTES:
            return None
        return ("svg", payload)

    m = _DATA_URI_RE.match(s)
    if not m:
        return None

    subtype = m.group(1).lower()
    is_b64 = bool(m.group(2))
    body = (m.group(3) or "").strip()
    if not body:
        return None

    if subtype == "svg+xml":
        if is_b64:
            try:
                decoded = base64.b64decode(re.sub(r"\s+", "", body), validate=False)
            except Exception:
                return None
            svg_text = decoded.decode("utf-8", errors="replace")
        else:
            svg_text = urllib.parse.unquote(body)
        clean_svg = sanitize_svg_markup(svg_text)
        if not clean_svg:
            return None
        payload = clean_svg.encode("utf-8")
        if len(payload) > MAX_EXAM_IMAGE_BYTES:
            return None
        return ("svg", payload)

    # Raster images must be base64-encoded
    if not is_b64:
        return None
    ext = "jpg" if subtype in ("jpeg", "jpg") else subtype
    try:
        raw_bytes = base64.b64decode(re.sub(r"\s+", "", body), validate=False)
    except Exception:
        return None
    if not raw_bytes or len(raw_bytes) > MAX_EXAM_IMAGE_BYTES:
        return None
    if not _validate_raster_magic(ext, raw_bytes):
        return None
    return (ext, raw_bytes)


def _write_dedup_file(media_dir: str, ext: str, payload: bytes) -> Tuple[str, bool]:
    """Atomically save `payload` under `<media_dir>/<sha256[:32]>.<ext>`. Returns `(filename, created_new)`."""
    os.makedirs(media_dir, exist_ok=True)
    digest = hashlib.sha256(payload).hexdigest()[:32]
    filename = f"{digest}.{ext}"
    dest = os.path.join(media_dir, filename)
    if os.path.isfile(dest) and os.path.getsize(dest) == len(payload):
        return filename, False

    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_em_", suffix=f".{ext}", dir=media_dir)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
        try:
            os.chmod(tmp_path, 0o644)
        except OSError:
            pass
        os.replace(tmp_path, dest)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    return filename, True


def save_exam_media_if_inline(
    raw_value: Any,
    *,
    media_dir: Optional[str] = None,
    db_path: Optional[str] = None,
) -> str:
    """
    If `raw_value` is a base64 `data:image/*` URI or raw inline `<svg>`, save it to
    `storage/exam_media/<sha256>.<ext>` and return `/exam-media/<sha256>.<ext>`.
    Otherwise return the trimmed URL unchanged (e.g. `/exam-media/...`, `/static/...`, `https://...`).
    """
    s = str(raw_value or "").strip()
    if not s:
        return ""
    if s.startswith(EXAM_MEDIA_URL_PREFIX) or s.startswith("/static/") or s.startswith("https://") or s.startswith("http://"):
        return s

    decoded = _decode_inline_image(s)
    if not decoded:
        # Reject untrusted schemes (javascript:, vbscript:, data:text/html, malformed inline URIs)
        return ""

    ext, payload = decoded
    target_dir = media_dir or get_exam_media_dir(db_path=db_path)
    filename, _ = _write_dedup_file(target_dir, ext, payload)
    return f"{EXAM_MEDIA_URL_PREFIX}{filename}"


def _extract_inline_media_in_json_obj(
    obj: Any,
    *,
    media_dir: str,
    stats: Dict[str, int],
) -> Tuple[Any, bool]:
    """Recursively replace inline base64/SVG strings inside a JSON object with `/exam-media/...` URLs."""
    if isinstance(obj, str):
        s = obj.strip()
        if s.startswith("data:image/") or (s.lower().startswith("<svg") and "</svg>" in s.lower()):
            new_url = save_exam_media_if_inline(s, media_dir=media_dir)
            if new_url and new_url != s and new_url.startswith(EXAM_MEDIA_URL_PREFIX):
                stats["snapshot_refs_replaced"] += 1
                return new_url, True
        return obj, False
    if isinstance(obj, list):
        changed = False
        out_list = []
        for item in obj:
            new_item, c = _extract_inline_media_in_json_obj(item, media_dir=media_dir, stats=stats)
            if c:
                changed = True
            out_list.append(new_item)
        return (out_list if changed else obj), changed
    if isinstance(obj, dict):
        changed = False
        out_dict = {}
        for k, v in obj.items():
            new_v, c = _extract_inline_media_in_json_obj(v, media_dir=media_dir, stats=stats)
            if c:
                changed = True
            out_dict[k] = new_v
        return (out_dict if changed else obj), changed
    return obj, False


def migrate_exam_db_media_to_files(
    *,
    db_path: Optional[str] = None,
    media_dir: Optional[str] = None,
    vacuum: bool = True,
) -> Dict[str, Any]:
    """
    Move all existing inline base64/SVG images out of `as_exams.sqlite3` into `storage/exam_media/`
    and optionally run `VACUUM` to reclaim disk space.

    Covers:
      - `mock_questions.image_url`, `mock_questions.solution_image_url`
      - `mock_question_options.image_url`
      - `mock_question_figures.image_url` (+ updates `mime_type`)
      - `mock_test_attempts.test_snapshot_json` (recursively replaces inline images in snapshots)
    """
    eff_db = os.path.abspath(db_path or get_default_exam_db_path())
    eff_media = os.path.abspath(media_dir or get_exam_media_dir(db_path=eff_db))
    os.makedirs(eff_media, exist_ok=True)

    size_before = os.path.getsize(eff_db) if os.path.isfile(eff_db) else 0
    stats: Dict[str, int] = {
        "questions_updated": 0,
        "options_updated": 0,
        "figures_updated": 0,
        "attempts_updated": 0,
        "snapshot_refs_replaced": 0,
        "images_replaced_total": 0,
    }

    conn = sqlite3.connect(eff_db, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            str(r[0])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        def _conv(val: Any) -> Tuple[str, bool]:
            s = str(val or "").strip()
            if not s:
                return "", False
            if not (s.startswith("data:image/") or (s.lower().startswith("<svg") and "</svg>" in s.lower())):
                return s, False
            new_url = save_exam_media_if_inline(s, media_dir=eff_media)
            if new_url and new_url != s and new_url.startswith(EXAM_MEDIA_URL_PREFIX):
                stats["images_replaced_total"] += 1
                return new_url, True
            return s, False

        # 1. mock_questions
        if "mock_questions" in tables:
            rows = conn.execute(
                """
                SELECT id, image_url, solution_image_url
                FROM mock_questions
                WHERE image_url LIKE 'data:image/%' OR image_url LIKE '<svg%'
                   OR solution_image_url LIKE 'data:image/%' OR solution_image_url LIKE '<svg%'
                """
            ).fetchall()
            for r in rows:
                new_img, c1 = _conv(r["image_url"])
                new_sol, c2 = _conv(r["solution_image_url"])
                if c1 or c2:
                    conn.execute(
                        "UPDATE mock_questions SET image_url = ?, solution_image_url = ? WHERE id = ?",
                        (new_img, new_sol, int(r["id"])),
                    )
                    stats["questions_updated"] += 1

        # 2. mock_question_options
        if "mock_question_options" in tables:
            rows = conn.execute(
                """
                SELECT id, image_url
                FROM mock_question_options
                WHERE image_url LIKE 'data:image/%' OR image_url LIKE '<svg%'
                """
            ).fetchall()
            for r in rows:
                new_img, changed = _conv(r["image_url"])
                if changed:
                    conn.execute(
                        "UPDATE mock_question_options SET image_url = ? WHERE id = ?",
                        (new_img, int(r["id"])),
                    )
                    stats["options_updated"] += 1

        # 3. mock_question_figures
        if "mock_question_figures" in tables:
            rows = conn.execute(
                """
                SELECT id, image_url, mime_type
                FROM mock_question_figures
                WHERE image_url LIKE 'data:image/%' OR image_url LIKE '<svg%'
                """
            ).fetchall()
            for r in rows:
                new_img, changed = _conv(r["image_url"])
                if changed:
                    mime = mime_type_for_url(new_img) or str(r["mime_type"] or "")
                    conn.execute(
                        "UPDATE mock_question_figures SET image_url = ?, mime_type = ? WHERE id = ?",
                        (new_img, mime, int(r["id"])),
                    )
                    stats["figures_updated"] += 1

        # 4. mock_test_attempts.test_snapshot_json
        if "mock_test_attempts" in tables:
            rows = conn.execute(
                """
                SELECT id, test_snapshot_json
                FROM mock_test_attempts
                WHERE instr(test_snapshot_json, 'data:image/') > 0
                   OR instr(lower(test_snapshot_json), '<svg') > 0
                """
            ).fetchall()
            for r in rows:
                raw_snap = str(r["test_snapshot_json"] or "")
                try:
                    parsed = json.loads(raw_snap)
                except Exception:
                    continue
                updated_obj, changed = _extract_inline_media_in_json_obj(parsed, media_dir=eff_media, stats=stats)
                if changed:
                    conn.execute(
                        "UPDATE mock_test_attempts SET test_snapshot_json = ? WHERE id = ?",
                        (json.dumps(updated_obj, ensure_ascii=False), int(r["id"])),
                    )
                    stats["attempts_updated"] += 1

        conn.commit()

        if vacuum:
            # Checkpoint WAL if active so VACUUM reclaims everything into the main sqlite3 file
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception:
                pass
            conn.execute("VACUUM;")
            conn.commit()

        integrity = conn.execute("PRAGMA integrity_check;").fetchall()
        integrity_ok = len(integrity) == 1 and str(integrity[0][0]).lower() == "ok"
    finally:
        conn.close()

    size_after = os.path.getsize(eff_db) if os.path.isfile(eff_db) else 0
    unique_files = [
        f for f in os.listdir(eff_media)
        if is_safe_exam_media_filename(f) and os.path.isfile(os.path.join(eff_media, f))
    ]
    return {
        "ok": integrity_ok,
        "db_path": eff_db,
        "media_dir": eff_media,
        "size_before_bytes": size_before,
        "size_after_bytes": size_after,
        "saved_bytes": max(0, size_before - size_after),
        "unique_media_files": len(unique_files),
        "integrity_ok": integrity_ok,
        **stats,
    }
