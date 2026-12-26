# Installation & Deployment Guide — Coaching Management Portal (`v1.0.0`)

This guide covers deploying **Coaching Management Portal v1.0.0** on:
1. **PythonAnywhere**
2. **Linux VPS / Cloud Server (Gunicorn + Nginx + systemd)**
3. **Local Machine (Windows PowerShell, macOS, Linux)**

---

## Prerequisites
- **Python 3.10+** (3.11 or 3.12 recommended)
- `git` and `pip`
- Writable disk space for SQLite databases (`storage/`) and uploads (`app/static/uploads/`)

---

## Option 1 — PythonAnywhere Deployment (No Virtualenv)

> For a full beginner-friendly walkthrough with screenshots checklist & troubleshooting, see **[PYTHONANYWHERE_SETUP.md](PYTHONANYWHERE_SETUP.md)**.

### Step 1: Clone & Install Dependencies (`--user`, NO Virtualenv)
Open a **Bash console** in PythonAnywhere:
```bash
git clone --depth 1 https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
pip3 install --user --no-cache-dir -r requirements.txt
```

### Step 2: Run the One-Command Installer
```bash
python3 install.py
```
The installer will:
- Verify writable runtime folders (`storage/logs`, `storage/private_docs`, `storage/office_receipts`, `app/static/uploads/photos`)
- Generate `config/institute.cfg` and `config/secrets.cfg` with strong random `FLASK_SECRET_KEY` and `MASTER_KEY`
- Initialize **both** databases: `storage/as_institute.sqlite3` and `storage/as_exams.sqlite3`
- Seed your initial **Administrator** and **Developer** accounts with hashed passwords
- Smoke-test `wsgi.application` and print your exact PythonAnywhere settings

### Step 3: Configure the PythonAnywhere **Web** Tab
1. Open the **Web** tab → **Add a new web app** → **Manual configuration** → choose the **same Python version** as `python3 --version` in Bash.
2. Set the following paths (replace `<username>` with your PythonAnywhere username):
   - **Source code:** `/home/<username>/coaching-management-portal`
   - **Working directory:** `/home/<username>/coaching-management-portal`
   - **Virtualenv:** *(Leave blank — no virtualenv needed!)*
3. Under **Static files**, add:
   - **URL:** `/static/`
   - **Directory:** `/home/<username>/coaching-management-portal/app/static`
4. Open the **WSGI configuration file** link and replace its contents with:
   ```python
   import os
   import sys

   path = '/home/<username>/coaching-management-portal'
   if path not in sys.path:
       sys.path.insert(0, path)

   os.environ['AS_ENV'] = 'production'
   from wsgi import application
   ```
5. Enable **Force HTTPS** under Security.
6. Click the green **Reload** button and visit `https://<username>.pythonanywhere.com`.

### Updating Later on PythonAnywhere
Your live databases (`storage/*.sqlite3`) and private configs (`config/institute.cfg`, `config/secrets.cfg`) are gitignored, so updates never overwrite your data:
```bash
cd ~/coaching-management-portal
git pull origin main
pip3 install --user --no-cache-dir -r requirements.txt
```
Then click **Reload** in the **Web** tab.

---

## Option 2 — Linux VPS / Production Server (Ubuntu / Debian)

```bash
sudo apt update && sudo apt install -y python3 python3-venv python3-pip git nginx
git clone https://github.com/adarshsahani1947/coaching-management-portal.git /opt/coaching-portal
cd /opt/coaching-portal
python3 -m venv .venv
source .venv/bin/activate
python install.py --install-deps --env production
pip install gunicorn
```

Create `/etc/systemd/system/coaching-portal.service`:
```ini
[Unit]
Description=Coaching Management Portal (Gunicorn)
After=network.target

[Service]
User=www-data
WorkingDirectory=/opt/coaching-portal
Environment="AS_ENV=production"
ExecStart=/opt/coaching-portal/.venv/bin/gunicorn -w 2 --threads 4 -b 127.0.0.1:8000 wsgi:application
Restart=always

[Install]
WantedBy=multi-user.target
```

Enable & start the service:
```bash
sudo chown -R www-data:www-data /opt/coaching-portal/storage /opt/coaching-portal/app/static/uploads /opt/coaching-portal/config
sudo systemctl daemon-reload
sudo systemctl enable --now coaching-portal
```

Sample Nginx reverse proxy (`/etc/nginx/sites-available/coaching-portal`):
```nginx
server {
    listen 80;
    server_name your-domain.example;

    location /static/ {
        alias /opt/coaching-portal/app/static/;
        expires 7d;
    }

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

---

## Option 3 — Local Machine Installation

### Windows (PowerShell)
```powershell
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python install.py --install-deps --env development
python run.py
```

### macOS / Linux
```bash
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
python3 -m venv .venv
source .venv/bin/activate
python install.py --install-deps --env development
python run.py
```

### Non-Interactive / Automated Install
```bash
python install.py --non-interactive --install-deps --env production \
  --centre-name "My Coaching Institute" \
  --admin-username admin \
  --admin-password "StrongPassword123!" \
  --admin-email admin@example.com
```

---

## Optional Configuration (`config/secrets.cfg` & `config/institute.cfg`)

- **Institute Branding:** Edit `config/institute.cfg` (name, address, phone, tagline, logo path). Hot-reloads automatically.
- **Email / SMS OTP:** Configure `OTP_CHANNEL_MODE`, `SMTP_*`, or `SMS_*` inside `config/secrets.cfg`. Always keep `ALLOW_TEST_OTP=false` in production.
- **Optional Real LLM for Live GK AI:** Built-in live Hindi/English Wikipedia + DuckDuckGo GK search works out of the box with **zero API key**. To optionally synthesize live search snippets with a free public OpenAI-compatible LLM (GitHub Models, Groq, or Gemini), uncomment `AI_API_KEY`, `AI_API_BASE_URL`, and `AI_MODEL` in `config/secrets.cfg`.

---

## Backup & Integrity Checks
```bash
python scripts/backup_database.py
python scripts/check_database_integrity.py
python scripts/restore_database.py --help
```
