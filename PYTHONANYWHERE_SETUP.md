# PythonAnywhere Fresh Account Setup Guide (No Virtualenv)

Deploy **Coaching Management Portal (`v1.0.0`)** on a brand-new PythonAnywhere account **without creating a virtualenv**. Every package installs cleanly into your user site-packages (`~/.local/lib/python3.X/site-packages`).

> **Important:** Make sure the **Python version** selected in the PythonAnywhere **Web** tab matches the `python3 --version` output in your **Bash console** (for example, both Python `3.10` or both Python `3.11`).

---

## Step 1 — Create Account & Open a Bash Console
1. Sign up at [pythonanywhere.com](https://www.pythonanywhere.com) (Beginner Free tier works!).
2. Go to the **Consoles** tab → click **Bash** under *Start a new console*.
3. Check your Python version:
   ```bash
   python3 --version
   ```
   Remember this exact major.minor version (e.g. `3.10` or `3.11`) for Step 5!

---

## Step 2 — Clone the Repository
```bash
cd ~
git clone --depth 1 https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
```

---

## Step 3 — Install Dependencies (NO Virtualenv)
Install directly into your user directory using `--user`:
```bash
pip3 install --user --no-cache-dir -r requirements.txt
```
*(Or let `install.py` do this automatically in Step 4 with `python3 install.py --install-deps`.)*

---

## Step 4 — Run the One-Command Installer (`install.py`)
```bash
python3 install.py
```
On PythonAnywhere, `install.py` automatically detects production mode and will:
1. Verify writable storage folders (`storage/logs`, `storage/private_docs`, `storage/office_receipts`, `app/static/uploads/photos`).
2. Prompt you for your institute name, admin username, admin email, strong password (`>= 10` characters, non-predictable), and developer username/password (or press Enter to auto-generate one).
3. Generate `config/institute.cfg` and `config/secrets.cfg` with strong random `FLASK_SECRET_KEY` and `MASTER_KEY`.
4. Initialize **both** SQLite databases:
   - `storage/as_institute.sqlite3` (core institute data)
   - `storage/as_exams.sqlite3` (dedicated CBT examination & question bank DB)
5. Seed your **Administrator** and **Developer** accounts with hashed passwords and smoke-test `wsgi.application`.

---

## Step 5 — Create Your Web App (Manual Configuration)
1. Open the **Web** tab in PythonAnywhere.
2. Click **Add a new web app** → **Next**.
3. Select **Manual configuration**.
4. Select the **exact same Python version** printed by `python3 --version` in Step 1 (e.g. `Python 3.10` or `Python 3.11`) → **Next**.

---

## Step 6 — Configure Paths & Static Files (Leave Virtualenv Blank!)
On the **Web** tab, replace `<username>` with your PythonAnywhere username:

| Setting | Value |
|---|---|
| **Source code** | `/home/<username>/coaching-management-portal` |
| **Working directory** | `/home/<username>/coaching-management-portal` |
| **Virtualenv** | *(Leave completely blank — NO virtualenv needed!)* |
| **Static files URL** | `/static/` |
| **Static files Directory** | `/home/<username>/coaching-management-portal/app/static` |

Scroll to **Security** and enable **Force HTTPS**.

---

## Step 7 — Update the WSGI Configuration File
In the **Web** tab under **Code**, click the **WSGI configuration file** link (e.g. `/var/www/<username>_pythonanywhere_com_wsgi.py`), delete everything inside it, and paste:

```python
import os
import sys

path = '/home/<username>/coaching-management-portal'
if path not in sys.path:
    sys.path.insert(0, path)

os.environ['AS_ENV'] = 'production'

from wsgi import application
```

> **Note on Test OTP (`032002`):** For security, Test OTP is **strictly disabled** whenever `AS_ENV='production'`. If you temporarily want to test OTP recovery/signup before configuring real SMTP/SMS credentials, set `os.environ['AS_ENV'] = 'staging'` in the WSGI file **and** set `OTP_CHANNEL_MODE=test`, `ALLOW_TEST_OTP=true`, `TEST_OTP_CODE=032002` in `config/secrets.cfg`. Switch back to `'production'` and `ALLOW_TEST_OTP=false` once live SMTP/SMS is ready!

Click **Save** at the top-right.

---

## Step 8 — Reload & Verify Your Live Portal
1. Return to the **Web** tab and click the green **Reload `<username>.pythonanywhere.com`** button.
2. Open:
   - **Main Portal / Login:** `https://<username>.pythonanywhere.com/login`
   - **Developer Console:** `https://<username>.pythonanywhere.com/developer/login`
   - **Guest Exam Portal:** `https://<username>.pythonanywhere.com/mocktest/guest`

---

## Troubleshooting Common PythonAnywhere Errors

| Problem | Fix |
|---|---|
| **`ModuleNotFoundError: No module named 'flask'`** (or `reportlab`, `cryptography`, `tzdata`, etc.) | Bash `python3` version didn't match the Web Tab Python version. Check `python3 --version` and install for the matching version, e.g. `python3.10 -m pip install --user -r requirements.txt`, then click **Reload**. |
| **`500 Internal Server Error`** | Click **Error log** on the **Web** tab and check the last lines. Most issues are a wrong path in the WSGI file or missing `--user` dependency. |
| **CSS/Images missing or unstyled page** | Confirm **Static files** has URL `/static/` and Directory `/home/<username>/coaching-management-portal/app/static`, then click **Reload**. |
| **`Insecure production bootstrap blocked`** | Re-run `python3 install.py` and enter a password with at least 10 characters that is not in the predictable list (`admin123`, `Admin@123`, `password123`, etc.). |
| **Want to check DB or reset config** | Run `python3 scripts/check_database_integrity.py` or `python3 scripts/backup_database.py` in Bash. |

---

## Updating Later (Zero Data Loss)
Because `storage/*.sqlite3`, `config/institute.cfg`, `config/secrets.cfg`, and uploaded photos are all gitignored, updates never overwrite your live data:
```bash
cd ~/coaching-management-portal
git pull origin main
pip3 install --user --no-cache-dir -r requirements.txt
```
Then click **Reload** in the **Web** tab.

---

## Optional: Real LLM Key for Live GK AI
The built-in **Live GK AI Assistant** (Hindi Wikipedia + English Wikipedia + DuckDuckGo Instant Answer search, defaulting to Hindi) works immediately with **zero API key**.
To optionally enhance answers with a free public OpenAI-compatible LLM (GitHub Models, Groq, or Gemini), edit `config/secrets.cfg` and uncomment `AI_API_KEY`, `AI_API_BASE_URL`, and `AI_MODEL`, then click **Reload**.
