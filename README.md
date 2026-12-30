# Coaching Management Portal

An all-in-one, browser-based Coaching Institute Management Portal and Online CBT Mock Test Platform built for **non-IT staff, teachers, students, and administrators**.

Everything runs with a clean Web UI (light mode & dark mode, English & Hindi) and two local SQLite databases — **no database server or coding knowledge required**.

---

## Key Highlights

- **Responsive Auto-Shrinking Sidebar**: On desktop (`≥ 1025px`), the navigation rail automatically shrinks to an icon strip and smoothly expands on hover or focus (with an optional pin button). On mobile (`≤ 1024px`), the drawer starts hidden and always displays full **icon + text labels** when opened.
- **Universal Typo-Tolerant Search & Per-Page Selector**: Shared cached typo-tolerant search across Students, Admissions, Faculty, Fees, Admit Cards, Documents, and Question Bank — with a unified **Show 10 / 15 / 25 / 50 / 100 per page** pagination selector.
- **Strict Admin-Configured Classes & Batches**: Define your exact allowed Classes (e.g., `Class 9, Class 10`) and Batches (e.g., `Morning, Evening`) in the **Setup Wizard** or **Modules** page. Only those configured options appear in Student/Teacher registration and enrollment dropdowns — and the server rejects any unconfigured value.
- **Bilingual English + Hindi/Hinglish Coaching Info & Registration**: Configure Hindi/Hinglish institute name, tagline, address, about text, courses, and highlights alongside English — switching to `हिं` updates the landing page, header, sidebar brand, and UI labels automatically. Offline transliteration (`hi_transliterate.js`, with `'India' → 'भारत'`) auto-fills editable Hindi names and addresses with zero Aadhaar/private government ID prompts.
- **Versatile Database-Driven Landing Page**: Hero + role-tabbed Sign-In split, active configured Classes/Batches strip (with live batch timings/rooms/seats), 4-card Quick Portal Services grid (live published CBT count, Online Admissions, **Instant QR / Token Verifier**, and EN/Hinglish switcher), Featured Public Mock Tests, Announcements, and Campus Contact strip.
- **Institute Manager & Productivity Suite**:
  - **Structured Classes & Batches** (`/admin/academic-structure`): bilingual names, default monthly tuition auto-fill on enrollment, batch timings, rooms & seat capacity.
  - **Fee Defaulters, Concessions & WhatsApp Reminders** (`/admin/finance/defaulters`): sibling/merit % or flat discounts, overdue list, CSV export & privacy-safe WhatsApp reminders (female numbers protected).
  - **Daily Cash Register & Expense Ledger** (`/admin/finance/cash-register`): fees split by payment mode & staff collector, faculty payouts, operating expenses & Net Surplus A4 closing sheet.
  - **Admission Enquiries CRM** (`/admin/enquiries`): walk-in/phone lead tracking with follow-up alerts and 1-click **Enroll →** prefill.
  - **Preview-First Bulk CSV Import & Roster Export** (`/admin/students/bulk-import`): validates configured classes/batches and usernames before atomic `YYNNN`/`YYNNNN` import.
  - **Class/Batch Study Notes & Homework** (`/admin/study-materials`, `/teacher/study-materials`, `/student/study-materials`): strict RBAC PDF/image sharing scoped by assigned Class & Batch.
  - **CBT Weak-Topic & Question Health Insights** (`/mocktest/insights`), **Student Auto-Built Mistake Notebook** (`/student/mistakes`), **Shareable Progress Card & Study Streak** (`/student/progress-card`), and **System Diagnostics & One-Click Rolling Backups** (`/admin/diagnostics`, `scripts/backup_database.py --keep 14`).
- **Scalable Admission Numbering (`YYNNN` → `YYNNNN`)**: Keeps familiar 5-digit admission numbers (`YY001`–`YY999`) and automatically rolls over atomically to 6 digits (`YY1000`–`YY9999`) — supporting up to **9,999 new admissions per year** without duplicates or schema conflicts.
- **Complete Online CBT Exam Engine**: Test Series Hub (*Chapter Test*, *Full Test*, *Subject Test*, *Previously Attempted*), single-screen instructions & language selector, standard and multi-section timed mode, diagram zoom lightbox, comprehension jump pill, question bookmarks, grid/list palette, solutions view, and **automatic 7-day cleanup of paused guest tests**.
- **Staged Mock Test Authoring, Seed Transitions & Full Bilingual Editing**: Import JSON/file question papers into an **editable preview before saving to the database**, with inactive/spinner progress-bar button transitions while loading or seeding. Inside **Edit & Qs** for any existing test, admins and authorized teachers can **edit every question in both English and Hindi** (question text, passage, options A–E, correct answers, explanations, marks, and optional figure/table JSON) — automatically recalculating linked test totals.
- **First-Time Web Setup Wizard (`/setup` & `/admin/setup`)**: Change the Admin username & password, enter institute details, choose branding colors, and enable/disable modules right from your browser.
- **Mobile-First 3-Step Fee Collection**: Touch-friendly month selector pills, quick presets (*Current Month*, *Next 3 Months*, *Full Quarter*), cross-year multi-month receipts, live receipt total, 12-month matrix, batch A4 PDF printing, WhatsApp receipt sharing, and Office Archive ZIP export.
- **Compact A4 & Selective Printing**: Every printed page uses tight 6mm A4 margins and automatically hides navbars, scrollbars, buttons, and floating icons. Admins can print **chosen data sections** for any **single student** (with audited unmasking for female records) or any **single teacher**.
- **Offline Exams & Attendance**: Admit cards, seating plans, bench slips, QR attendance scanner, daily/monthly student & faculty attendance, salary payouts, and printable report cards.

---

## 3-Step Quick Start

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
2. **Initialize config & start the portal:**
   ```bash
   python install.py
   python main.py
   ```
3. **Open in your browser:**
   Go to `http://127.0.0.1:5000` — on a fresh install, you are guided straight to the **First-Time Setup Wizard (`/setup`)** to create your Admin login and institute profile.

> For detailed Windows/Mac/Linux and **PythonAnywhere** cloud hosting steps, see **[SETUP_GUIDE.md](SETUP_GUIDE.md)**.  
> For a complete list of capabilities and everyday non-IT management instructions, see **[COMPLETE_USER_AND_MANAGEMENT_GUIDE.md](COMPLETE_USER_AND_MANAGEMENT_GUIDE.md)**.

---

## Clean Folder Guide

Only the files needed to run, configure, back up, and use the portal are kept here:

```text
coaching-management-portal/
├── main.py                  # Start the web app locally
├── wsgi.py                  # Cloud hosting entrypoint (PythonAnywhere)
├── install.py               # One-command setup & folder initializer
├── requirements.txt         # Required Python packages
├── README.md                # This overview
├── SETUP_GUIDE.md           # Step-by-step installation & hosting guide
├── COMPLETE_USER_AND_MANAGEMENT_GUIDE.md  # Full feature & non-IT user manual
├── config/                  # Institute & secret config templates (auto-managed by /setup)
├── scripts/                 # Database backup, restore & integrity check tools
├── storage/                 # Auto-created SQLite databases, uploads & logs
├── exam_system/             # Offline/online exam hub, PDF papers & Exam DB migrations
│   └── exam_hub_routes.py
└── app/                     # Main Flask application
    ├── factory.py           # App startup, security headers & blueprints
    ├── version.py           # Current version number
    ├── config/              # Settings & feature flag definitions
    ├── core/                # Security, sessions, audit, encryption & India geography data
    ├── database/            # Main ERP SQLite schema & migrations
    ├── api/v1/              # JSON API endpoints (portal_api_routes.py)
    ├── services/            # Helpers, localization (EN/HI), QR & PDF generators
    ├── modules/             # Feature areas (admin, setup, teacher, student, mocktest, etc.)
    ├── templates/           # Web pages + organized app/templates/print/ templates
    ├── static/              # Stylesheets, JavaScript, logos & mock diagrams
    └── translations/        # English (en.json) & Hindi (hi.json) language files
```

---

## Helpful Maintenance Commands

- **Backup databases:** `python scripts/backup_database.py`
- **Restore a backup:** `python scripts/restore_database.py <backup.zip>`
- **Verify database health:** `python scripts/check_database_integrity.py`
