"""
Coaching Management Portal — PythonAnywhere WSGI Entrypoint (`wsgi.py`).

In PythonAnywhere Web Tab -> WSGI configuration file:
    import sys
    path = '/home/<your-username>/<repo-folder>'
    if path not in sys.path:
        sys.path.insert(0, path)
    from wsgi import application
"""

import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _load_dotenv(dotenv_path: str) -> None:
    """Load simple KEY=VALUE pairs from `.env` without overriding explicit environment vars."""
    if not os.path.isfile(dotenv_path):
        return
    try:
        with open(dotenv_path, "r", encoding="utf-8") as fh:
            for raw_line in fh:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if key:
                    os.environ.setdefault(key, value)
    except OSError:
        pass


_load_dotenv(os.path.join(PROJECT_ROOT, ".env"))
os.environ.setdefault("AS_ENV", "production")

from main import app as application  # noqa: E402,F401
