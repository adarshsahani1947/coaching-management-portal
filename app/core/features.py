"""
AS Institute Portal — Database-Backed Feature Flag Engine (`app/core/features.py`)

Features:
  - Backed by `feature_flags` & immutable `feature_flag_history` tables.
  - Short TTL process cache keyed by DB path with immediate invalidation on updates.
  - Role-aware enforcement (`allowed_roles_json`) used by backend decorators & UI.
  - Automatically syncs mapped legacy `module_*` / `institute_settings` keys.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.config.feature_catalog import FEATURE_FLAG_CATALOG, FEATURE_FLAG_MAP
from app.database.schema import get_db_connection, get_db_path, set_setting

_CACHE_LOCK = threading.Lock()
_CACHE_DATA: Dict[str, Tuple[float, Dict[str, Dict[str, Any]]]] = {}
_CACHE_TTL_SEC = 30.0


def invalidate_feature_cache() -> None:
    with _CACHE_LOCK:
        _CACHE_DATA.clear()
    try:
        from app.core.cache import ttl_invalidate
        ttl_invalidate(prefix="settings:")
        ttl_invalidate(prefix="modules:")
        ttl_invalidate(prefix="ctx:")
    except Exception:
        pass


def _load_flags_from_db(conn: Any = None) -> Dict[str, Dict[str, Any]]:
    owns = conn is None
    c = conn or get_db_connection()
    out: Dict[str, Dict[str, Any]] = {}
    for item in FEATURE_FLAG_CATALOG:
        out[item["key"]] = {
            "key": item["key"],
            "title": item["title"],
            "category": item["category"],
            "description": item["description"],
            "enabled": bool(item["default_enabled"]),
            "allowed_roles": list(item["allowed_roles"]),
            "config": {},
            "updated_by": "System",
            "updated_at": "",
        }
    try:
        rows = c.execute("SELECT * FROM feature_flags ORDER BY category ASC, title ASC").fetchall()
        for r in rows:
            k = str(r["key"])
            try:
                roles = json.loads(r["allowed_roles_json"] or "[]")
            except Exception:
                roles = ["admin"]
            try:
                cfg = json.loads(r["config_json"] or "{}")
            except Exception:
                cfg = {}
            out[k] = {
                "key": k,
                "title": str(r["title"]),
                "category": str(r["category"]),
                "description": str(r["description"]),
                "enabled": bool(int(r["enabled"] or 0)),
                "allowed_roles": roles if isinstance(roles, list) else ["admin"],
                "config": cfg if isinstance(cfg, dict) else {},
                "updated_by": str(r["updated_by"] or "System"),
                "updated_at": str(r["updated_at"] or ""),
            }
    except Exception:
        pass
    finally:
        if owns:
            c.close()
    return out


def get_all_feature_flags(conn: Any = None, *, bypass_cache: bool = False) -> Dict[str, Dict[str, Any]]:
    if conn is not None or bypass_cache:
        return _load_flags_from_db(conn=conn)
    db_key = get_db_path()
    now = time.time()
    with _CACHE_LOCK:
        cached = _CACHE_DATA.get(db_key)
        if cached and (now - cached[0]) < _CACHE_TTL_SEC:
            return cached[1]
    flags = _load_flags_from_db()
    with _CACHE_LOCK:
        _CACHE_DATA[db_key] = (now, flags)
    return flags


def is_feature_enabled(flag_key: str, *, role: Optional[str] = None, conn: Any = None) -> bool:
    """Check whether a feature flag is enabled globally (and permitted for `role` if provided)."""
    flags = get_all_feature_flags(conn=conn)
    spec = flags.get(flag_key)
    if not spec:
        return True
    if not spec["enabled"]:
        return False
    if role and role not in ("admin", "developer"):
        allowed = [str(r).lower() for r in spec.get("allowed_roles") or []]
        if allowed and role.lower() not in allowed:
            return False
    return True


def get_feature_bool_map(conn: Any = None) -> Dict[str, bool]:
    return {k: bool(v["enabled"]) for k, v in get_all_feature_flags(conn=conn).items()}


def set_feature_flag(
    flag_key: str,
    enabled: bool,
    *,
    allowed_roles: Optional[List[str]] = None,
    config: Optional[Dict[str, Any]] = None,
    changed_by: str = "Admin",
    changed_role: str = "admin",
    conn: Any = None,
) -> Dict[str, Any]:
    """Update a feature flag, record immutable audit history, sync legacy key, and invalidate cache."""
    if flag_key not in FEATURE_FLAG_MAP:
        raise ValueError(f"Unknown feature flag: {flag_key}")
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    owns = conn is None
    c = conn or get_db_connection()
    try:
        prev = c.execute("SELECT * FROM feature_flags WHERE key = ?", (flag_key,)).fetchone()
        old_enabled = int(prev["enabled"]) if prev else None
        old_cfg = str(prev["config_json"] or "{}") if prev else "{}"
        new_roles = allowed_roles if allowed_roles is not None else (
            json.loads(prev["allowed_roles_json"]) if prev else FEATURE_FLAG_MAP[flag_key]["allowed_roles"]
        )
        new_cfg = json.dumps(config, ensure_ascii=False) if config is not None else old_cfg
        meta = FEATURE_FLAG_MAP[flag_key]
        c.execute(
            """
            INSERT INTO feature_flags
                (key, title, category, description, enabled, allowed_roles_json, config_json, updated_by, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                enabled = excluded.enabled,
                allowed_roles_json = excluded.allowed_roles_json,
                config_json = excluded.config_json,
                updated_by = excluded.updated_by,
                updated_at = excluded.updated_at
            """,
            (
                flag_key,
                meta["title"],
                meta["category"],
                meta["description"],
                1 if enabled else 0,
                json.dumps(new_roles),
                new_cfg,
                changed_by[:80],
                now_utc,
            ),
        )
        c.execute(
            """
            INSERT INTO feature_flag_history
                (flag_key, old_enabled, new_enabled, old_config_json, new_config_json, changed_by, changed_role, changed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (flag_key, old_enabled, 1 if enabled else 0, old_cfg, new_cfg, changed_by[:80], changed_role[:32], now_utc),
        )
        legacy_key = meta.get("legacy_key")
        if legacy_key:
            set_setting(legacy_key, "1" if enabled else "0", updated_by=changed_by, conn=c)
        if owns:
            c.commit()
    finally:
        if owns:
            c.close()
    invalidate_feature_cache()
    return get_all_feature_flags(bypass_cache=True)[flag_key]


def get_feature_flag_history(limit: int = 50, flag_key: Optional[str] = None, conn: Any = None) -> List[Dict[str, Any]]:
    owns = conn is None
    c = conn or get_db_connection()
    try:
        if flag_key:
            rows = c.execute(
                "SELECT * FROM feature_flag_history WHERE flag_key = ? ORDER BY id DESC LIMIT ?",
                (flag_key, max(1, min(200, limit))),
            ).fetchall()
        else:
            rows = c.execute(
                "SELECT * FROM feature_flag_history ORDER BY id DESC LIMIT ?",
                (max(1, min(200, limit)),),
            ).fetchall()
        return [dict(r) for r in rows]
    finally:
        if owns:
            c.close()
