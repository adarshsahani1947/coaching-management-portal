"""
Structured JSON Logging & Error Tracking Hook (`app/core/observability.py`)

Provides:
  - Structured JSON log emitter carrying request correlation IDs (`request_id`),
    latency, SQL query counts, and actor role (never logging secrets or raw PII).
  - Optional Sentry SDK initialization when `SENTRY_DSN` is set in environment.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, Optional

_obs_log = logging.getLogger("as_structured")
_SENTRY_INITIALIZED = False


def init_optional_sentry() -> bool:
    """Initialize Sentry error tracking if `SENTRY_DSN` is configured and `sentry_sdk` is installed."""
    global _SENTRY_INITIALIZED
    if _SENTRY_INITIALIZED:
        return True
    dsn = (os.environ.get("SENTRY_DSN") or "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk  # type: ignore[import-not-found]
        from sentry_sdk.integrations.flask import FlaskIntegration  # type: ignore[import-not-found]

        sentry_sdk.init(
            dsn=dsn,
            integrations=[FlaskIntegration()],
            traces_sample_rate=float(os.environ.get("SENTRY_TRACES_RATE", "0.05") or 0.05),
            send_default_pii=False,
        )
        _SENTRY_INITIALIZED = True
        return True
    except (ImportError, ValueError, RuntimeError) as exc:
        _obs_log.warning("Sentry initialization skipped: %s", exc)
        return False


def format_structured_event(
    event: str,
    *,
    level: str = "INFO",
    request_id: str = "",
    method: str = "",
    path: str = "",
    status: Optional[int] = None,
    elapsed_ms: Optional[float] = None,
    query_count: Optional[int] = None,
    role: str = "",
    extra: Optional[Dict[str, Any]] = None,
) -> str:
    """Format a compact JSON log line safe for ELK/Loki/Cloud Logging ingestion."""
    payload: Dict[str, Any] = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "level": level.upper(),
        "event": event,
    }
    if request_id:
        payload["request_id"] = request_id
    if method:
        payload["method"] = method
    if path:
        payload["path"] = path
    if status is not None:
        payload["status"] = int(status)
    if elapsed_ms is not None:
        payload["elapsed_ms"] = round(float(elapsed_ms), 2)
    if query_count is not None:
        payload["db_queries"] = int(query_count)
    if role:
        payload["role"] = role
    if extra:
        payload["extra"] = extra
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
