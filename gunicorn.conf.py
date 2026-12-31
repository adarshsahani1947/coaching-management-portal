"""Production Gunicorn WSGI configuration (`gunicorn.conf.py`)."""

from __future__ import annotations

import multiprocessing
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
# Keep worker count conservative for SQLite write-lock friendliness; tune up when migrating to PostgreSQL
workers = int(os.environ.get("GUNICORN_WORKERS", str(min(4, max(2, multiprocessing.cpu_count())))))
threads = int(os.environ.get("GUNICORN_THREADS", "2"))
worker_class = "gthread"
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "60"))
graceful_timeout = 30
keepalive = 5
max_requests = 1000
max_requests_jitter = 100
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info")
