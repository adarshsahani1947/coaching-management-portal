# Changelog

All notable changes to **Coaching Management Portal** are documented in this file.

## [1.0.0] - 2026-12-26 — Initial Release

### Added
- **Multi-Role Platform:** Complete web workspaces for **Administrator**, **Faculty / Teacher**, **Student**, and **Developer** with server-side RBAC, single-active-session controls, CSRF protection, CSP headers, PBKDF2-SHA256 hashing, and audit logs.
- **Modern Electric Indigo SaaS UI:** Collapsible sidebar with search/pin/reorder customization, Light & Dark modes (`color-scheme` parity), responsive mobile layouts (`360px`–`1440px`), pure-SVG DB-backed dashboard charts, and full **English / Hindi** UI translation.
- **Unique 5-Digit Admission Numbers (`YYNNN`):** Atomic, concurrency-safe `TEXT` ID allocation preserving leading zeros.
- **Dedicated Examination Database & Bilingual CBT System:**
  - Separate SQLite exam database for question bank, tests, sections, attempts, answers, and analytics.
  - Secure **Guest Examination Portal** (5-digit Admission No + DOB verification or Walk-In Guest mode, candidate confirmation, eligible tests, 2-step instructions & language gate).
  - Full **Live CBT Runner** with server-controlled countdown timer, 5-state accessible palette, Pause/Resume rules, Mark for Review, Clear Response, Reading Passage split layout, offline math rendering, offline retry queue, and auto-submit.
  - **Match-the-Following Table Builder** & **AI PDF-to-JSON/HTML Master Prompt Importer** with `[AI Generated]` explanation tagging.
  - **Result Analytics & Review:** Score distribution chart, rank, accuracy, top rankers, and solution review.
- **Offline Exams & Same-Line Class Seating:**
  - Multi-room seating generator with custom rows, columns, and students per bench.
  - **Same Line / One Behind One** (`class_seat_line_same_col`) and **Whole Bench Column Per Class** (`class_bench_col_line`) modes with configurable class line order, anti-adjacent mixing, gender policies, pure-numeric unique seating roll numbers, notice-board charts, bench slips, offline sign-in rosters, and QR-verified admit cards.
- **Fees, Instant Receipt Popup & WhatsApp Sharing:**
  - 12-month fee matrix & defaulter ledger with 1-up / 2-up / 3-up / combined Student+Office A4 PDF receipts and QR verification tokens.
  - Instant post-payment popup modal with print and direct WhatsApp sharing options.
  - One-click WhatsApp share buttons on fee receipts, public links, admit cards, notices, and exam marksheets.
- **Color-Coded Attendance:** Daily student & faculty attendance registers with vibrant Present/Absent/Leave/Half-Day buttons, tinted rows, auto-save, future-date blocking, and PDF exports.
- **Live GK & Math AI Assistant:** Real-time Hindi/English Wikipedia + DuckDuckGo Instant Answer search (defaults to Hindi with EN & HI+EN toggle), clickable source links, safe zero-`eval` step-by-step math solver, optional OpenAI-compatible LLM hook (`AI_API_KEY`), draggable launcher/drawer, and auto-idle transparency.
- **One-Command Installer (`install.py`):** Automatic virtualenv dependency install, config generation (`config/institute.cfg` & `config/secrets.cfg`), dual-DB initialization, Admin/Developer seeding, WSGI smoke check, and printed PythonAnywhere setup guide.
