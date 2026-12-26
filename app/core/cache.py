"""
Lightweight thread-safe in-memory TTL cache for low-resource hosting (PythonAnywhere).

Zero external dependencies (no Redis/Memcached required). Used strictly for
non-sensitive shared reference data (settings, module flags, public notices,
subject catalog, appearance defaults). Never store personal student data here.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

_LOCK = threading.RLock()
_STORE: Dict[str, Tuple[float, Any]] = {}
_HITS = 0
_MISSES = 0

DEFAULT_TTL_SEC = 30.0
_MAX_ENTRIES = 256


def ttl_get(key: str) -> Any:
    """Return cached value if present and unexpired, else `None`."""
    global _HITS, _MISSES
    now = time.monotonic()
    with _LOCK:
        entry = _STORE.get(key)
        if entry is None:
            _MISSES += 1
            return None
        exp, val = entry
        if now >= exp:
            _STORE.pop(key, None)
            _MISSES += 1
            return None
        _HITS += 1
        return val


def ttl_set(key: str, value: Any, ttl_sec: float = DEFAULT_TTL_SEC) -> Any:
    """Store a value with TTL (in seconds) and evict oldest entries if capped."""
    now = time.monotonic()
    with _LOCK:
        if len(_STORE) >= _MAX_ENTRIES:
            expired = [k for k, (e, _) in _STORE.items() if now >= e]
            for k in expired:
                _STORE.pop(k, None)
            if len(_STORE) >= _MAX_ENTRIES:
                oldest_key = min(_STORE.items(), key=lambda kv: kv[1][0])[0]
                _STORE.pop(oldest_key, None)
        _STORE[key] = (now + max(1.0, float(ttl_sec)), value)
    return value


def ttl_get_or_load(key: str, loader: Callable[[], Any], ttl_sec: float = DEFAULT_TTL_SEC) -> Any:
    """Fetch from cache or call `loader()` on miss."""
    hit = ttl_get(key)
    if hit is not None:
        return hit
    val = loader()
    if val is not None:
        ttl_set(key, val, ttl_sec=ttl_sec)
    return val


def ttl_invalidate(*keys: str, prefix: Optional[str] = None) -> int:
    """Remove specific keys or all keys matching `prefix`."""
    removed = 0
    with _LOCK:
        for k in keys:
            if k in _STORE:
                _STORE.pop(k, None)
                removed += 1
        if prefix:
            targets = [k for k in _STORE if k.startswith(prefix)]
            for k in targets:
                _STORE.pop(k, None)
                removed += 1
    return removed


def ttl_clear() -> int:
    """Clear all cached entries."""
    with _LOCK:
        count = len(_STORE)
        _STORE.clear()
        return count


def ttl_stats() -> Dict[str, Any]:
    """Return lightweight cache metrics for the Developer Console."""
    now = time.monotonic()
    with _LOCK:
        active = sum(1 for _, (e, _) in _STORE.items() if now < e)
        total = _HITS + _MISSES
        return {
            "active_entries": active,
            "total_entries": len(_STORE),
            "hits": _HITS,
            "misses": _MISSES,
            "hit_rate_pct": round((_HITS / total) * 100.0, 1) if total else 0.0,
        }
