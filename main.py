"""
Coaching Management Portal — Main Application Entrypoint (`main.py`)
Developed by Adarsh Sahani.
Run locally with `python main.py` or deploy via `wsgi.py` on PythonAnywhere.
"""

from __future__ import annotations

import os

from app.factory import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    host = os.environ.get("HOST", "127.0.0.1")
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host=host, port=port, debug=debug)
