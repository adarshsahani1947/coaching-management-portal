# PythonAnywhere Deployment Guide

This application is tuned specifically for **PythonAnywhere** (pure-Python ReportLab PDFs with zero Pango/Cairo dependencies, compressed logos, gated Hindi JS bundles, low-memory single-worker WSGI patterns, and SQLite fast-path schema versioning).

## 1. Clone or Pull the Repository (PA Bash Console)

```bash
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
bash scripts/pythonanywhere_setup.sh
```

For future updates:

```bash
cd ~/coaching-management-portal
git pull origin main
bash scripts/pythonanywhere_setup.sh
```

## 2. Configure the Web Tab

Open **Web** in your PythonAnywhere dashboard and create a **Manual configuration** web app (Python 3.11 or 3.10):

| Setting | Value |
| --- | --- |
| **Source code** | `/home/<your-username>/coaching-management-portal` |
| **Working directory** | `/home/<your-username>/coaching-management-portal` |
| **Virtualenv** | `/home/<your-username>/.virtualenvs/cmp-venv` |
| **Static files** | URL `/static/` → Directory `/home/<your-username>/coaching-management-portal/app/static` |
| **Force HTTPS** | **Enabled** |

Replace your PythonAnywhere WSGI configuration file with:

```python
import sys

path = '/home/<your-username>/coaching-management-portal'
if path not in sys.path:
    sys.path.insert(0, path)

from wsgi import application
```

> `wsgi.py` automatically loads `.env` from the repository root (without overriding explicit host variables) and sets `AS_ENV=production`.

## 3. Recommended `.env` Variables

```dotenv
AS_ENV=production
FLASK_SECRET_KEY=<generated-random-secret>
AS_DATA_ENCRYPTION_KEY=<generated-random-key>
SESSION_COOKIE_SECURE=1
TRUST_PROXY=1
ALLOWED_HOSTS=<your-username>.pythonanywhere.com
```

> Keep `.env`, `.secret_key`, `config/secrets.cfg`, and `storage/*.sqlite3` private and never commit them to Git.

## 4. Reload & Daily Backup Task

1. Click **Reload** in the PythonAnywhere **Web** tab.
2. Verify `https://<your-username>.pythonanywhere.com/healthz` returns HTTP 200.
3. Optional — under **Tasks**, schedule a daily backup:
   ```bash
   cd ~/coaching-management-portal && ~/.virtualenvs/cmp-venv/bin/python -c "from app.database.schema import create_online_backup_zip; data, name = create_online_backup_zip(); open('storage/backups/' + name, 'wb').write(data)"
   ```

## 5. Architecture Notes for PythonAnywhere

- **PDFs & Prints:** Pure-Python ReportLab generates receipts, marksheets (with vector QR verification), and landscape monthly attendance matrices; HTML/CSS print (`/mocktest/print/<id>`) is the primary engine for complex Devanagari Hindi shaping.
- **SQLite Concurrency:** `gunicorn.conf.py` defaults to `workers=1`, `worker_class="gthread"`, `threads=4` to prevent SQLite write-lock contention.
- **Fast Cold Starts:** `sync_schema()` checks `schema_migrations` (`CURRENT_SCHEMA_VERSION = "2.1.0"`) and skips redundant DDL on already-migrated databases.
