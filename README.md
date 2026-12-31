# Coaching Management Portal

An all-in-one, browser-based **Coaching Institute Management Portal** and **Online CBT Mock Test Platform** built for non-IT administrators, teachers, and students.

Everything runs on Python + Flask with two local SQLite databases and external content-addressed exam media storage — **no external database server required**.

---

## 1-Command Universal Setup (Any Hosting)

Works on **Local Computers (Windows / macOS / Linux)**, **PythonAnywhere**, **Linux VPS (Gunicorn + Nginx)**, and **Docker / Cloud PaaS**:

```bash
git clone https://github.com/adarshsahani1947/coaching-management-portal.git
cd coaching-management-portal
python3 install.py
```

`install.py` asks **only mandatory deployment & server settings** (with examples, defaults, and `b` to go back at any step) — all institute branding (name, logo, classes, batches) and Admin profile details are completed in the browser on first login:
- Automatically checks and offers to install `requirements.txt`
- Hosting target & runtime mode (Local / PythonAnywhere / Linux VPS / Docker-Cloud)
- Cryptographic secret & encryption keys (auto-generated or custom)
- Bootstrap Administrator & Developer login credentials
- **OTP Delivery Selection** (strict 6-digit OTPs, 10-minute temporary TTL, latest-OTP-only):
  - **Test OTP Mode** (custom 6-digit code, e.g. `123456`)
  - **Email OTP (SMTP)** (Gmail, Zoho, Outlook, or Custom SMTP)
  - **SMS Gateway** (Fast2SMS, Twilio, or Custom HTTPS Webhook)
  - **Both Email + SMS** or **Configure Later**
- Databases & external exam media folder (`storage/exam_media/`)
- Final review & jump-to-edit summary, database initialization, WSGI smoke check, and tailored launch instructions

To update server/OTP/key settings later, run:

```bash
python3 install.py --reconfigure
```

> Full step-by-step hosting instructions: **[SETUP_GUIDE.md](SETUP_GUIDE.md)**  
> Complete capability list & daily non-IT management manual: **[COMPLETE_USER_AND_MANAGEMENT_GUIDE.md](COMPLETE_USER_AND_MANAGEMENT_GUIDE.md)**

---

## Key Capabilities

- **Clean Modern Landing Page with Top Announcements Banner**: Active institute announcements appear right at the **top of the landing page** so students and parents never miss important notices, followed by the split Hero + Role-Tabbed Sign-In (`Student` / `Faculty` / `Admin`), 3-card utility strip (Live CBT Count, Online Admissions, Instant QR/Token Verifier), Featured Public Mock Tests, Offered Programs/Batches, and Campus Contact — full Light/Dark & English/Hindi support.
- **Mandatory First-Login Web Setup Wizard (`/admin/setup`) & Live Branding**: On first login after deployment, the Admin is guided directly to complete their **Admin Profile**, **Institute Name**, **Institute Logo upload**, tagline, contact details, classes/batches, and enabled modules — and can update any of them (including Logo and Admin Profile Photo) anytime later from `/admin/setup` or `/admin/profile`.
- **Self-Service Profile Photo & Document Review with Approval Workflow**: Students, Faculty, and Admins can view their own uploaded profile photo and ID documents directly on their profile page. Contact/address updates save immediately, while Student & Faculty changes to core identity, profile photo, or ID documents require Admin/Faculty review and approval before replacing official records.
- **Student Admissions, Privacy & Directory**: Auto-Hindi transliteration, optional document uploads (zero Aadhaar prompts), scalable `YYNNN` → `YYNNNN` admission numbers, female contact masking with audited reveal, batch promotion, and ID cards.
- **Mobile-First 3-Step Fee Collection & Clean A4 PDFs**: Multi-month pill selector, cross-year receipts, 12-month fee matrix, clean official Student/Office A4 receipts (1-up / 2-up / 3-up / Combined / Office Archive ZIP) with zero clutter or technical banners.
- **Attendance & Faculty Payroll**: Daily/monthly student attendance with Portrait & Landscape A4 print support, faculty attendance, class/subject assignments, granular permissions, and salary payouts.
- **Offline Exams & QR Scanner**: Exam scheduling, Admit Cards (1/2/3 per page), Seating Plans, Bench Slips, QR exam-hall check-in, locked marks entry with approval workflow, and Report Cards.
- **Complete Online CBT Mock Test Platform**:
  - Bilingual English/Hindi runner, server-synced timer, standard & multi-section timed modes, diagram zoom lightbox, bookmarks, solutions, and automatic 7-day cleanup of paused guest attempts.
  - Staged JSON paper import with editable preview before saving, full bilingual question editing, Admin-only permanent test deletion, and live Question/Route Error Reports on Admin & Teacher dashboards.
  - **External Content-Addressed Exam Media Storage**: Base64 images and SVGs imported from JSON are automatically extracted into deduplicated files in `storage/exam_media/` served securely at `/exam-media/<file>` — keeping `as_exams.sqlite3` fast and lightweight.
- **Institute Manager & Productivity Suite**: Academic Structure (`/admin/academic-structure`), Fee Defaulters & Concessions, Daily Cash Register & Expenses, Enquiries CRM, Bulk CSV Import, Class/Batch Study Materials, CBT Insights, Student Mistake Notebook, Progress Card, and Diagnostics.
- **Strict 6-Digit Temporary OTP Security**: Every OTP is strictly 6 digits, stored hashed for **10 minutes only**, auto-pruned upon expiry, and immediately replaced whenever a new OTP is dispatched so only the latest code works.

---

## Repository Structure

Only production code, setup/maintenance scripts, and documentation are tracked in Git (zero test data or runtime databases):

```text
coaching-management-portal/
├── install.py                               # Universal interactive setup & reconfigurator
├── main.py                                  # Local development entrypoint
├── wsgi.py                                  # Production WSGI entrypoint (PythonAnywhere / Gunicorn)
├── requirements.txt                         # Python package dependencies
├── .env.example                             # Environment variables reference template
├── README.md                                # Project overview
├── SETUP_GUIDE.md                           # Multi-host installation & deployment guide
├── COMPLETE_USER_AND_MANAGEMENT_GUIDE.md    # Complete capabilities & non-IT user manual
├── config/
│   ├── institute.example.cfg                # Institute branding & academic config template
│   └── secrets.example.cfg                  # Secrets, OTP & AI keys template
├── scripts/
│   ├── backup_database.py                   # Rolling ZIP backup of SQLite DBs & config
│   ├── restore_database.py                  # Safe restore from backup ZIP
│   ├── check_database_integrity.py          # PRAGMA integrity_check & schema health check
│   └── migrate_exam_media_to_files.py       # Extract existing DB inline images -> storage/exam_media/ + VACUUM
├── storage/                                 # Auto-populated runtime directory (gitignored)
│   ├── exam_media/                          # Deduplicated CBT question/option/figure images
│   ├── logs/                                # Application & audit logs
│   ├── office_receipts/                     # Optional office archive outputs
│   └── private_docs/                        # Private student/faculty uploads
├── exam_system/                             # Dedicated CBT & Exam DB package
│   ├── database/                            # Exam SQLite connection & migrations
│   ├── exports/                             # Printable A4 question paper PDF generator
│   ├── imports/                             # PDF/JSON paper importer & parser
│   ├── services/                            # Exam service & external media storage (`media_storage.py`)
│   └── exam_hub_routes.py                   # Exam hub routes
└── app/                                     # Main Flask ERP application
    ├── factory.py                           # App factory, security headers, caching & blueprints
    ├── version.py                           # Semantic release version (v1.0.0)
    ├── config/                              # Hot-reloading settings, `.env` loader & feature catalog
    ├── core/                                # Auth, MFA, sessions, encryption, audit & India geography
    ├── database/                            # Main ERP SQLite schema & migrations
    ├── api/v1/                              # REST API routes
    ├── services/                            # Helpers, localization, OTP notifications, QR & PDF engines
    ├── modules/                             # Feature blueprints (admin, setup, teacher, student, exams, etc.)
    ├── templates/                           # Jinja2 views + clean A4 print templates (`app/templates/print/`)
    ├── static/                              # Modular CSS, JavaScript & branding assets
    └── translations/                        # English (`en.json`) & Hindi (`hi.json`) catalogs
```

---

## Maintenance Commands

```bash
python3 install.py --check                       # Verify environment, configs & DB files
python3 install.py --reconfigure                 # Interactively update any setting (OTP, branding, keys)
python3 scripts/backup_database.py --keep 14     # Create rolling backup ZIP
python3 scripts/check_database_integrity.py      # Verify SQLite DB integrity
python3 scripts/restore_database.py <backup.zip> # Restore databases from a backup ZIP
python3 scripts/migrate_exam_media_to_files.py   # Move legacy inline DB images to storage/exam_media/ + VACUUM
```
