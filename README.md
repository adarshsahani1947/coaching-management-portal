# Coaching Management Portal

An all-in-one, browser-based Coaching Institute Management Portal and Online CBT Mock Test Platform built for **non-IT staff, teachers, students, and administrators**.

Everything runs with a clean Web UI (light mode & dark mode, English & Hindi) and two local SQLite databases — **no database server or coding knowledge required**.

---

## Key Highlights

- **First-Time Web Setup Wizard (`/setup` & `/admin/setup`)**: Change the Admin username & password, enter institute details, choose branding colors, and enable/disable modules right from your browser.
- **Mobile-First 3-Step Fee Collection**: Touch-friendly month selector pills, quick presets (*Current Month*, *Next 3 Months*, *Full Quarter*), cross-year multi-month receipts, live receipt total, 12-month matrix, batch A4 PDF printing, WhatsApp receipt sharing, and Office Archive ZIP export.
- **Compact A4 & Selective Printing**: Every printed page uses tight 6mm A4 margins and automatically hides navbars, scrollbars, buttons, and floating icons. Admins can print **chosen data sections** for any **single student** (with audited unmasking for female records) or any **single teacher**.
- **Complete Online CBT Exam Engine**: Test Series Hub (*Chapter Test*, *Full Test*, *Subject Test*, *Previously Attempted*), single-screen instructions & language selector, standard and multi-section timed mode, diagram zoom lightbox, comprehension jump pill, question bookmarks, grid/list palette, solutions view, and **automatic 7-day cleanup of paused guest tests**.
- **Staged Mock Test Authoring & Live Error Reports**: Import JSON/file question papers into an **editable preview before saving to the database**, delete/edit individual questions before or after seeding, Admin-only permanent test deletion, and live question & route error alerts shown on **both Admin and Teacher dashboards**.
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
