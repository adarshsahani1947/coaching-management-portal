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

from main import app as application  # noqa: E402,F401
