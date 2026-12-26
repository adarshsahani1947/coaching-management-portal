# Coaching Management Portal (`v1.0.0`)

A modern, lightweight, multi-role **Coaching Management Portal** built with **Flask**, **SQLite** (dual-database architecture separating core institute data from the examination question bank), and a responsive **Electric Indigo SaaS UI** with full **Light/Dark Mode** and **English/Hindi** support.

---

## Key Features

- **Four Role-Isolated Workspaces:**
  - **Administrator:** Students, admissions & approval queue, faculty & granular permissions, color-coded attendance, 12-month fee ledger & QR receipts, offline exams & randomized seating, admit cards, notices, transport/bus routes, appearance & modular service settings, and audit logs.
  - **Faculty / Teacher:** Assigned classes & batches, daily attendance register, marks entry, fee collection (when permitted), mock tests & question bank, notices, and personal payouts.
  - **Student:** Academic overview, digital ID card, attendance summary, fee ledger & QR receipts, released admit cards, session-wise marksheets & re-evaluation requests, and bilingual CBT mock tests.
  - **Developer Console (`/developer/login`):** Restricted technical diagnostics, read-only SQL explorer (with sensitive column redaction), cache stats/flush, integrity check, security self-audit, and online backups.
- **Unique 5-Digit Admission Numbers (`YYNNN`):** Atomic, concurrency-safe `TEXT` admission numbers preserving leading zeros (e.g., `26001`–`26999`).
- **Dedicated Examination Database & Bilingual CBT Engine:**
  - Separate SQLite database for question bank, tests, sections, attempts, answers, and analytics.
  - **Guest Examination Portal:** Verify via 5-digit Admission No + Date of Birth (or Walk-In Guest mode) → Candidate Confirmation → Eligible Tests → 2-Step Instructions & Language Selection → Live CBT Runner (server-controlled timer, 5-state palette, Pause/Resume rules, Mark for Review, Clear Response, auto-submit, offline retry queue).
  - **Match-the-Following Table Builder** & **AI PDF-to-JSON/HTML Master Prompt Importer** (with `[AI Generated]` explanation tagging).
  - **Result Analytics:** Score distribution SVG, rank, accuracy, top rankers, and solution review.
- **Offline Exams & Same-Line Class Seating:**
  - Multi-room seating generator supporting custom rows, columns, and students per bench.
  - **Same Line / One Behind One** (`class_seat_line_same_col`) puts the same class front-to-back per vertical seat-line for effortless question-paper distribution while keeping adjacent students from different classes — plus **Whole Bench Column Per Class** (`class_bench_col_line`), mixed anti-adjacent, gender policies, and printable notice-board charts / QR-verified admit cards.
- **Fee Ledger, Instant Receipt Popup & WhatsApp Sharing:**
  - 12-month fee matrix & defaulter ledger, 1-up / 2-up / 3-up / combined Student+Office A4 PDF receipts with QR verification tokens.
  - **Instant Post-Payment Popup:** Updating a fee automatically opens print & direct **WhatsApp** share options.
  - One-click **WhatsApp Sharing** across fee receipts, public admission/guest-exam links, admit cards, notices, and exam marksheets.
- **Live GK & Math AI Assistant (Hindi Default):**
  - Searches **Hindi Wikipedia**, **English Wikipedia** (auto-bridged to Hindi via `langlinks`), and **DuckDuckGo Instant Answer API** live with clickable source citations.
  - Defaults to **Hindi (`हिंदी`)** with instant switching to **English** or **HI+EN**. Includes a safe zero-`eval` step-by-step math solver and optional OpenAI-compatible LLM hook (`AI_API_KEY` for GitHub Models / Groq / Gemini).
  - **Draggable & Auto-Transparent:** Move the floating launcher or open drawer anywhere (mouse/touch); shrinks and becomes semi-transparent when idle so page content stays readable.
- **Security & Performance:**
  - PBKDF2-SHA256 password hashing, CSRF protection, CSP headers, single-active-session enforcement, inactivity auto-logout, brute-force lockout with live countdown, audited sensitive-data views, rate limiting, and per-file `mtime` static cache busting.
  - Zero heavy runtime dependencies — runs smoothly on **PythonAnywhere**, modest Linux VPS servers, and local machines.

---

## Quick Start & Installation

See [INSTALLATION.md](INSTALLATION.md) for the complete guide. Summary for every environment:

### 1. PythonAnywhere (No Virtualenv — Recommended One-Command Setup)
> **Step-by-step new-account guide:** [PYTHONANYWHERE_SETUP.md](PYTHONANYWHERE_SETUP.md)

Open a **Bash console** on PythonAnywhere:
```bash
git clone --depth 1 https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
pip3 install --user --no-cache-dir -r requirements.txt
python3 install.py
```
`install.py` automatically generates `config/institute.cfg` and `config/secrets.cfg` with strong random keys, initializes both SQLite databases, seeds the Admin & Developer accounts, runs a WSGI smoke test, and prints your exact **WSGI configuration file** and **Web Tab settings** (leave **Virtualenv blank**, map `/static/` → `<project>/app/static`).

### 2. Linux VPS / Production Server (Ubuntu / Debian)
```bash
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
python3 -m venv .venv
source .venv/bin/activate
python install.py --install-deps --env production
pip install gunicorn
gunicorn -w 2 -b 0.0.0.0:8000 wsgi:application
```

### 3. Local Machine (Windows PowerShell / macOS / Linux)
```powershell
# Windows PowerShell
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python install.py --install-deps --env development
python run.py
```
```bash
# macOS / Linux
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
python3 -m venv .venv
source .venv/bin/activate
python install.py --install-deps --env development
python run.py
```
Open `http://127.0.0.1:5000` (or the port printed by `run.py`).

---

## Running Automated Tests
```bash
pytest -q
```

## License & Credits
Built by **Adarsh Sahani** — Coaching Management Portal `v1.0.0`.
