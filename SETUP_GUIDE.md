# Setup & Deployment Guide (Non-IT Friendly)

This guide walks you step by step through installing, starting, and launching the **Coaching Management Portal** on your own computer **or** on the web (PythonAnywhere), with **no coding required**.

---

## Part 1 — Running on Your Own Computer (Windows / Mac / Linux)

### Step 1: Install Python
- Install **Python 3.10, 3.11, or 3.12** from [python.org](https://www.python.org/downloads/).
- On Windows, be sure to tick **"Add Python to PATH"** during installation.

### Step 2: Open a Terminal in the Portal Folder
- **Windows:** Open the portal folder in File Explorer, click the address bar, type `cmd`, and press **Enter**.
- **Mac / Linux:** Open Terminal and navigate to the portal folder.

### Step 3: Install Required Packages (One Time Only)
```bash
pip install -r requirements.txt
```

### Step 4: Run the Helper Setup Script
```bash
python install.py
```
This prepares the `config/` and `storage/` folders safely without overwriting existing data.

### Step 5: Start the Portal
```bash
python main.py
```
Leave the black terminal window open while using the portal, and open your web browser to:
```text
http://127.0.0.1:5000
```

---

## Part 2 — First-Time Web Setup Wizard (No Config Editing!)

When you open the portal for the very first time on a fresh database, you are automatically redirected to **`/setup`**.

Follow the 4 guided steps right inside your browser:

1. **Admin Account** — Choose your permanent **Admin Username**, **Full Name**, and a **strong password** (at least 8 characters; common words like `admin123` or `password` are blocked for your safety).
2. **Institute Details** — Enter your coaching center's short name, full name, tagline, address, phone number, email, currency symbol, and academic session (e.g., `2026-27`).
3. **Theme & Modules** — Pick your brand color preset, Light or Dark mode, and switch individual modules on or off (Fees, Attendance, Offline Exams, Online CBT Mock Tests, Admissions, QR Scanner, AI Assistant, etc.).
4. **Review & Launch** — Double-check your summary and click **Launch Portal**.

### Updating Settings Later
- Once first-time setup is finished, `/setup` locks automatically so outsiders can never touch it.
- Anytime you want to change institute details, branding, theme, or Admin credentials later, log in as **Admin** and click **Setup Wizard** in the left sidebar (`/admin/setup`) or visit **Profile** (`/admin/profile`).
- Changing your Admin username or password always requires entering your **current password** for protection.

---

## Part 3 — Hosting Online with PythonAnywhere

1. Upload this portal folder to your PythonAnywhere account (via **Files** or `git clone`).
2. Open a **Bash console** on PythonAnywhere and run:
   ```bash
   cd ~/coaching-management-portal
   pip3 install --user -r requirements.txt
   python3 install.py
   ```
3. In the **Web** tab:
   - Click **Add a new web app → Manual configuration → Python 3.10** (or 3.11 / 3.12 — no virtualenv is required).
   - Set **Source code** and **Working directory** to your portal folder (e.g., `/home/<your-username>/coaching-management-portal`).
   - Click the **WSGI configuration file** link, delete its sample lines, and paste:
     ```python
     import sys
     path = '/home/<your-username>/coaching-management-portal'
     if path not in sys.path:
         sys.path.insert(0, path)
     from wsgi import application
     ```
   - Under **Static files**, add:
     - **URL:** `/static/`
     - **Directory:** `/home/<your-username>/coaching-management-portal/app/static`
   - Turn on **Force HTTPS** under Security.
4. Click the green **Reload** button and visit `https://<your-username>.pythonanywhere.com`. The **First-Time Web Setup Wizard** opens right away!

---

## Part 4 — Optional Email, SMS & AI Settings (`config/secrets.cfg`)

Everything works out of the box without editing any file. If you later want real OTP emails, SMS, or an external AI model:

1. Copy `config/secrets.example.cfg` to `config/secrets.cfg` (or create it if needed; `install.py` prepares the folder).
2. Fill in only the optional keys you have:
   - **Email (SMTP):** host, port, username, password, sender address.
   - **AI Assistant:** optional `AI_API_KEY`, `AI_API_BASE_URL`, and `AI_MODEL` (built-in Wikipedia/math/portal helper works without any key).
   - **Security Key:** set `AS_DATA_ENCRYPTION_KEY` as an environment variable in production so encrypted fields always stay readable across restarts.
3. Restart/Reload the portal.

> **Never share `config/secrets.cfg` or `.secret_key` with anyone.**

---

## Part 5 — Backups & Data Safety

All your data lives in two safe database files plus uploaded photos/documents inside the `storage/` folder.

- **Take a backup (recommended every week):**
  ```bash
  python scripts/backup_database.py
  ```
  Save the created backup `.zip` file to Google Drive, a USB drive, or another computer.
- **Check database health:**
  ```bash
  python scripts/check_database_integrity.py
  ```
- **Restore from a backup:**
  ```bash
  python scripts/restore_database.py path/to/your_backup.zip
  ```

---

## Part 6 — Quick Troubleshooting

| Problem | Easy Fix |
|---|---|
| Portal doesn't start (`ModuleNotFoundError`) | Run `pip install -r requirements.txt` again inside the same Python environment. |
| Browser says `/setup` is locked | First-time setup is already done. Log in as **Admin** at `/` and open **Setup Wizard** (`/admin/setup`). |
| Forgot Admin password | Use **Reset Password** on the login page (if email/SMS OTP is configured), or contact your **Developer** login account. |
| Charts or styles look old after an update | Press `Ctrl + Shift + R` (or hard-refresh on mobile) to reload cached CSS/JS. |
| Printed page cuts off or looks zoomed out | Set Paper Size to **A4**, Margins to **Default/Minimum**, and turn **Headers & Footers OFF** in the browser print dialog. |
