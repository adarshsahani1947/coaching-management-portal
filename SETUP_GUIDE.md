# Setup & Multi-Host Deployment Guide

This guide explains how to clone, configure, and launch the **Coaching Management Portal** on **any** hosting platform using one interactive script: **`python3 install.py`**.

---

## Prerequisites

- **Python 3.10, 3.11, or 3.12** ([python.org](https://www.python.org/downloads/) — on Windows, tick *"Add Python to PATH"*).
- **Git** (or download & unzip the repository).

---

## Universal Quick Setup (Works Everywhere)

After cloning the repository on your computer, Linux VPS, PythonAnywhere, or cloud container, run just **one command**:

```bash
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
python3 install.py
```

### What `install.py` Guides You Through
At every prompt, `install.py` shows an **example** and a **default** value. Type **`b`** at any prompt (or inside any OTP sub-menu) to go back and change an earlier answer.

1. **Dependencies Check**: Detects any missing packages from `requirements.txt` and offers to install them automatically.
2. **Hosting Platform & Runtime**: Choose **Local Computer**, **PythonAnywhere**, **Linux VPS**, or **Docker / Cloud PaaS**.
3. **Institute Identity & Localization**: Institute name, tagline, address, phone, email, language (`en`/`hi`), currency, timezone, academic session, allowed Classes, Batches, and admission number format.
4. **Security Keys & Session Policy**: Auto-generates strong random `FLASK_SECRET_KEY`, `MASTER_KEY`, and `AS_DATA_ENCRYPTION_KEY` (or lets you provide your own), plus inactivity timeout and login lockout limits.
5. **Admin & Developer Accounts**: Seed your initial Admin account immediately or defer Admin creation to the browser **First-Time Setup Wizard (`/setup`)**.
6. **OTP Delivery Setup (Strict 6-Digit, 10-Minute Temporary TTL)**:
   - **Test OTP Mode**: Prompts for an exact 6-digit numeric code (e.g. `123456`; rejects letters or wrong lengths with a clear error).
   - **Email OTP (SMTP)**: Presets for Gmail (App Password), Zoho, Outlook, or Custom SMTP.
   - **SMS Gateway**: Branching setup for **Fast2SMS**, **Twilio**, or **Custom HTTPS Webhook**.
   - **Both Email + SMS** or **Configure Later**.
   - Press `b` inside any provider's prompts to return to the OTP delivery menu and choose a different method.
7. **Databases, External Exam Media & Optional AI**: Paths for Main DB (`storage/as_institute.sqlite3`), Exam DB (`storage/as_exams.sqlite3`), external exam media directory (`storage/exam_media/`), and optional VidyaAI LLM provider (built-in Wikipedia/Math works with zero API key).
8. **Review & Jump-to-Edit Summary**: Inspect all sections (secrets masked), type `1`–`6` to edit any section, or press `s` to write `config/institute.cfg`, `config/secrets.cfg`, and `.env` (permissions `0600`), initialize both databases cleanly with zero test data, and print exact launch commands for your platform.

> Need to change OTP delivery, SMTP credentials, or branding later? Run:
> ```bash
> python3 install.py --reconfigure
> ```

---

## Platform-Specific Launch Steps

### 1. Local Computer (Windows / macOS / Linux)
```bash
python3 main.py          # Windows: python main.py
```
Open `http://127.0.0.1:5000` in your browser.

### 2. PythonAnywhere
1. Open a PythonAnywhere **Bash console**, clone the repo, and run `python3 install.py` (choose option **2. PythonAnywhere**).
2. In the **Web** tab → **Add a new web app → Manual configuration → Python 3.10** (or matching Python version — no virtualenv required):
   - **Source code:** `/home/<your-username>/coaching-management-portal`
   - **Working directory:** `/home/<your-username>/coaching-management-portal`
   - **Static files:** URL `/static/` → Directory `/home/<your-username>/coaching-management-portal/app/static`
   - **Force HTTPS:** Enabled
3. Replace the **WSGI configuration file** with:
   ```python
   import os, sys
   path = '/home/<your-username>/coaching-management-portal'
   if path not in sys.path:
       sys.path.insert(0, path)
   os.environ['AS_ENV'] = 'production'
   from wsgi import application
   ```
4. Click **Reload** and open `https://<your-username>.pythonanywhere.com`.

### 3. Linux Server / VPS (Ubuntu / Debian + Gunicorn + Nginx)
```bash
pip3 install gunicorn
gunicorn -w 2 -b 0.0.0.0:8000 wsgi:application
```
Place Nginx or Caddy in front with TLS/HTTPS proxying to `127.0.0.1:8000`, and manage Gunicorn via a `systemd` service unit.

### 4. Docker / Cloud PaaS (Render / Railway / Fly.io)
- **Start command:** `gunicorn -w 2 -b 0.0.0.0:${PORT:-8000} wsgi:application`
- **Persistent volumes:** Mount persistent storage on `storage/` (databases + `exam_media/` + uploads) and `config/` (or supply secrets via platform environment variables).

---

## Non-Interactive & Automation Flags

```bash
python3 install.py --check                       # Check Python, packages, configs & DBs
python3 install.py --reconfigure                 # Edit existing setup interactively
python3 install.py --install-deps                # Auto-install requirements.txt first
python3 install.py --non-interactive --hosting local \
  --centre-name "My Academy" --admin-username admin \
  --admin-password "StrongPassword!2026" \
  --otp-mode test --test-otp 123456
```

---

## Backups, Exam Media Migration & Health Checks

| Task | Command |
|---|---|
| Take rolling backup ZIP | `python3 scripts/backup_database.py --keep 14` |
| Verify DB integrity | `python3 scripts/check_database_integrity.py` |
| Restore backup ZIP | `python3 scripts/restore_database.py path/to/backup.zip` |
| Move legacy inline exam images out of SQLite into `storage/exam_media/` & `VACUUM` | `python3 scripts/migrate_exam_media_to_files.py` |

> **Security:** Never commit or share `config/secrets.cfg`, `.env`, or `.secret_key`. All three are excluded in `.gitignore`.
