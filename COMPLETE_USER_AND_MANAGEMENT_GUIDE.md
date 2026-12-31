# Complete Capabilities & Non-IT Management Guide

Welcome! This manual lists **every capability** of your Coaching Management Portal and explains **how to manage the entire system easily** from the web browser — designed for institute owners, principals, office staff, and teachers without an IT background.

---

## 1. Who Uses the Portal? (Roles & Access)

| Role | Login Tab | What They Can Do |
|---|---|---|
| **Administrator (Principal/Owner)** | **Admin** | Full control of students, teachers, fees, attendance, offline exams, online CBT mock tests, selective printing, reports, centres, themes, modules, and setup wizard. |
| **Faculty / Teacher** | **Faculty** | Work inside permissions granted by Admin: mark attendance, update fees (if allowed), enroll/edit students, enter exam marks, review question/route errors, and create/manage their own mock tests. Cannot permanently delete tests. |
| **Student** | **Student** | View attendance, fee ledger & download QR-verified receipts, admit cards, report cards, digital ID card, take CBT mock tests, bookmark questions, review solutions, and report question issues. |
| **Walk-In / Registered Guest** | **Enter Exam Portal →** | Attempt guest-enabled CBT mock tests with zero portal account. Paused unfinished guest attempts are **automatically deleted after 7 days** so the database stays clean. |
| **Developer** | **Developer** link | Technical health, logs, rate-limit unlock, and audited emergency access. |

---

## 2. Complete Capability List

### A. Setup, Branding & System Controls
- **Universal Mandatory-Only Terminal Installer (`python3 install.py`)**: Single post-clone setup script for Local, PythonAnywhere, Linux VPS, or Docker/Cloud hosting asking only mandatory deployment config (Hosting, Security Keys, Bootstrap Admin/Developer credentials, branching strict 6-digit OTP delivery, and DB/Storage paths) with examples and Back (`b`) navigation. Re-run anytime with `python3 install.py --reconfigure`.
- **Mandatory First-Login Web Setup Wizard (`/admin/setup`)**: On first Admin login after fresh deployment, the portal opens `/admin/setup` so the Administrator sets up their own Admin Profile (Full Name, Email, Phone), Institute Name, **Institute Logo upload**, Tagline, Address, Classes/Batches, and Modules right in the browser — and can update any of them anytime later.
- **Strict 6-Digit Temporary OTP Security**: Every verification OTP (recovery, password reset, optional registration) is strictly 6 numeric digits, stored hashed temporarily for **10 minutes only** with automatic pruning, and immediately replaced if a new OTP is requested so only the latest code works.
- **Profile Photo & Document Review Across All Roles (`/admin/profile`, `/teacher/profile`, `/student/profile`)**:
  - **Students & Faculty** can review their complete profile, view/download their own uploaded Profile Photo and ID Document, update contact/address immediately, and submit **approval-gated** requests to update core identity details, upload a new Profile Photo, or upload a new ID Document (Admins/authorized Faculty preview the uploaded files side-by-side in `/admin/admissions` before approving).
  - **Admins** can view/update their own Admin Profile Photo, upload or replace the **Institute Logo**, manage Principal/Collector Signatures, and change username/password (always verifying current password).
- **Theme & Appearance (`/admin/appearance`)**: Switch Light/Dark mode, choose color presets (Indigo, Sky, Emerald, Teal, Violet, Slate, Amber, Rose), spacing, font scale, and optionally allow personal user theme overrides.
- **Feature Control Center (`/admin/control-center`)**: Enable/disable individual portal features with one switch and manage optional AI settings securely.
- **Multi-Centre Support (`/admin/centres`)**: Add coaching branches with separate admission numbering prefixes.
- **English / Hindi / Hinglish Switching**: Every user can switch instantly between English and natural Hindi/Hinglish using the shared translation catalog (verified for key parity) and Admin-configured bilingual institute details (name, tagline, address, about, courses, and highlights).
- **Clean Modern Landing Page with Top Announcements**: Important active announcements appear prominently right at the **top of the landing page** above the Hero & Role-Tabbed Sign-In so visitors never miss notices, followed by the 3-card utility row (Live CBT Count, Online Admissions, **Instant QR / Token Verifier**), Featured Public Mock Tests, Offered Classes/Batches/Courses, and Campus Contact card.
- **Responsive Sidebar & Navigation**: On desktop (`≥ 1025px`), the sidebar automatically collapses to an icon rail and expands smoothly on hover or focus (with a pin/collapse control). On mobile (`≤ 1024px`), the drawer starts hidden and always displays full **icon + text labels** when opened, closing automatically on link tap, backdrop click, or `Escape`.
- **Unified Search & Pagination**: All major lists support 5-minute cached typo-tolerant search (including English and Hindi names where applicable) and a shared **Show 10 / 15 / 25 / 50 / 100 / page** selector that preserves active filters.
- **Mobile-Ready Everywhere**: Every page, table, dashboard, picker, and fee form adapts cleanly to single-column phones and tablets with large touch targets.

### B. Student Admissions, Privacy & Records
- **Strict Admin-Configured Classes & Batches**: Set your exact Classes and Batches once in **Setup Wizard (`/admin/setup`)** or **Modules (`/admin/modules`)**. Every registration and enrollment dropdown strictly shows **only** those configured options, enforced on both frontend and server (while preserving legacy values when editing older student records).
- **Bilingual Auto-Hindi Self-Registration & Enrollment**: As you type English names or addresses during registration or enrollment (including Admin faculty registration), a lightweight offline transliterator (`hi_transliterate.js`, with `'India' → 'भारत'`) automatically fills editable Hindi Devanagari fields (with a quick `↻` refresh button). Manual edits in Hindi are preserved.
- **Privacy-First Optional Uploads (No Aadhaar Required)**: Public student and faculty registration forms do **not** ask for Aadhaar or private government ID numbers. Applicants may optionally attach a passport photo or supporting document (e.g., previous marksheet or transfer slip).
- **Class & Batch Scoped Document Viewer (`/admin/documents` & `/teacher/documents`)**: Admins filter uploaded photos and optional documents by Class, Batch, or typo search. Authorized **Class Teachers** can view **only** their assigned Class/Batch uploads; teachers with admission-approval permission can view pending application uploads; unassigned teachers receive **HTTP 403 Access Denied**.
- **Scalable Unique Admission Numbers (`YYNNN` → `YYNNNN`)**: New students receive atomic 5-digit numbers (`YY001`–`YY999`) and automatically roll over to 6 digits (`YY1000`–`YY9999`) once 999 admissions are issued in a year — supporting up to **9,999 unique admissions per year** with database-level uniqueness and trigger validation.
- **Approval Queue (`/admin/admissions`)**: Review complete applications (including Hindi name/address when provided) side-by-side before approving into active roster.
- **Search-First Directory (`/admin/students`)**: Fast typo-tolerant search (selectable `10 / 15 / 25 / 50 / 100` per page) that matches English & Hindi names, admission numbers, roll numbers, and contacts.
- **Student Dossier (`/admin/students/<id>`)**: Full profile, attendance totals, fee history, ID card, edit, and delete controls.
- **Female Candidate Privacy Protection**: Mobile numbers, email addresses, and legacy ID numbers for female students are **automatically masked** on screens and printouts. When an Admin genuinely needs to view/print unmasked contacts, clicking **Reveal Contact (Audited)** logs the action permanently in the **Sensitive Access Audit Log** (who, when, IP, and reason).
- **Batch Promotion (`/admin/promotion`)**: Move an entire class to the next session in one action.
- **Digital & Batch ID Cards**: Single printable ID card or dense 2×4 (8 cards per A4 page) sheets.

### C. Fee Collection & Receipts (Redesigned Easy 3-Step Flow)
Open **Fees** (`/admin/fees` or `/teacher/fees`). It works effortlessly on both phones and desktops in a single clean column:

1. **Snapshot Bar**: Shows *Collected*, *Paid Students*, and *Due Students* at a glance. Expand **Change Snapshot Scope** to switch between specific Month, Academic Session, or Whole Year.
2. **Step 1 — Find & Select Student**: Type name, 5- or 6-digit admission number, roll number, or mobile and click **Search**. Once picked, a clear student banner shows their class, batch, admission number, monthly fee, and quick links to **Dossier** / **Print Data**.
3. **Step 2 — Select Month(s)**: Tap large touch-friendly month pills (e.g., *Apr 26*, *May 26*) or use one-tap presets: **Current Month**, **Next 3 Months**, **Full Quarter**, **Clear**. Expand **Cross-Year Months** to include next calendar year (e.g., Dec 2026 + Jan 2027 on one receipt!).
4. **Step 3 — Amount & Payment Mode**: Toggle **Per-Month Amount** vs **Combined Lump Sum**, verify tuition/transport fees (auto-filled from the student's profile), tap **Cash / UPI / Bank / Card**, set date/notes, check the high-contrast **Single Receipt Total**, and click **Collect Fee & Generate Receipt**.
- **Break & Clear Unpaid Controls**: Mark leave/break months or remove accidental unpaid entries in one click.
- **Instant Success Popup**: Immediately print **1-up / 2-up / 3-up / Both (Student+Office)** or send the receipt via **WhatsApp** (female numbers are never auto-filled).
- **12-Month Fee Matrix**: Click **Apply** with optional class/batch/gender/status filters to see paid/due/break status for all 12 months.
- **Recent Receipts & Batch A4 Print**: Tick checkboxes across multiple receipts and print them together as 1-up, 2-up, or 3-up A4 PDFs.
- **Bulk Office Archive ZIP (Admin)**: Expand the bottom box to download office receipt PDFs filtered by date or period.

### D. Attendance & Faculty Payroll
- **Student Attendance**: Daily class marking (Present / Absent / Leave) with instant auto-save and monthly matrix registers.
- **Faculty Attendance (`/admin/faculty-attendance`)**: Daily Present / Absent / Leave / Half-Day marking and monthly summary.
- **Faculty Hub & Permissions (`/admin/faculty`)**: Register teachers, assign Class Teachers (by Class or by Teacher name), and toggle exact checkboxes for *Enroll Students*, *Edit Students*, *Approve Admissions*, *Collect Fees*, *Manage Exam Marks*, and *Post Web Notices*.
- **Faculty Salary & Payouts (`/admin/faculty-payouts`)**: Record monthly salary payments with payment mode, date, and reference number, plus one-click selective print for any teacher.

### E. Offline Exams & QR Attendance
- **Exam Creation & Subjects**: Define exams, target classes/batches, pass percentages, and subjects.
- **Admit Cards**: Generate and print 1, 2, or 3 admit cards per A4 page with QR verification codes.
- **Seating Plan & Bench Slips**: Auto-arrange rooms and benches (with gender seating options), print master room charts, bench roll slips, and offline attendance sign-in rosters.
- **QR Attendance Scanner**: Scan student admit cards from a phone/webcam to mark exam-hall attendance instantaneously.
- **Marks Entry & Audit**: Teachers enter marks for assigned subjects; edits after the lock window go through the 3-way approval workflow.
- **Report Cards**: Print 1, 2, or 3 polished A4 progress report cards per page with optional rank and principal signature.

### F. Online CBT Mock Tests (Complete Modern Experience)
- **Test Series Hub** (`/mocktest/student` & `/mocktest/public`): Underline tabs for **Chapter Test**, **Full Test**, **Subject Test**, and **Previously Attempted**; category explorer; negative-score display; score progress bars with cutoff marker; and a **Syllabus** popup on every test.
- **Streamlined Pre-Exam Gate**: Single-screen instructions, language selector (*English / Hindi*), declaration checkbox, and **Agree and Continue** button — automatically matching your institute's Light or Dark mode.
- **CBT Exam Runner**:
  - Compact topbar with circular pause button, stacked countdown timer + title, `E | अ` bilingual switcher (auto-hidden on single-language sections), and palette toggle.
  - Supports both **Standard Mode** and **Multi-Section Timed Mode** (`PART - A/B/C`, answered count pill, `Last X Mins` alert badge, sequential lock, and submit-section confirmation).
  - Question bar with Q# badge, per-question timer, `+pos / -neg` marks, **⚠ Report Issue**, persistent **Bookmark** ribbon, and **☆/★ Star** toggle.
  - Clean interleaved diagram layout, numbered option cards (`1.`–`4.`) supporting option images with **⤢ Zoom Lightbox**, and bidirectional **Jump to Question ⌄ ↔ Jump to Comprehension ⌃** pill for passage questions.
  - Right-hand drawer with **Grid View | List View**, **? Symbols** 8-row guide modal, dynamic **Mark For Review ↔ Unmark Review**, and clear 4-row submit/pause confirmation popups.
- **Solutions & Analytics**: Full score card, chapter/subject/difficulty breakdown, relational question/option/explanation figures, reattempt history, and **⚠ Report** button right inside solutions.
- **Automatic 7-Day Guest Cleanup**: Unfinished/paused **Guest** attempts older than **7 days** are automatically and permanently deleted (along with their child answer/visit/event/bookmark rows) whenever new exams run — keeping your database fast and clutter-free with zero manual work.

### G. Mock Test Authoring, Staged JSON Import & Live Error Reports
Open **Mock Tests → Manage** (`/mocktest/manage`):

- **Staged JSON / File Import (Zero Premature DB Writes!)**:
  1. Upload a JSON paper file (or paste raw JSON) and click **Load & Preview**. Nothing is written to the database yet!
  2. Review and **edit** the test title, category, duration, positive/negative marks, passing marks, UI mode, syllabus, language, and status.
  3. **Edit or delete** individual questions right in the preview table before saving.
  4. Click **Seed Test to Database** to save the entire test + questions atomically in one transaction (while loading/seeding, action buttons lock automatically and display a live spinner/status progress bar so duplicate submissions cannot happen; if any error exists, nothing partial is saved).
- **Edit Existing Tests & Full Bilingual Question Editor**: Click **Edit** on any existing test to update metadata, click **✏️ Edit** next to any question to open the bilingual editor (English & Hindi question text, passage, subject/topic/chapter, options A–E with correct-answer checkboxes, EN/HI explanations, marks, status, and advanced figure/table JSON — recalculating linked test totals automatically), or click **🗑️ Remove** to unlink a question (with optional orphan cleanup). Historical submitted student attempts stay intact!
- **Admin-Only Permanent Test Delete**: Only **Admins** can delete an entire mock test (teachers receive an access-denied message). Deleting clears the test and all linked sections, attempts, results, answers, and optionally orphan questions from the Exam DB.
- **External Exam Media Storage (`storage/exam_media/`)**: Any base64 image or inline SVG imported via JSON is automatically saved as a deduplicated file under `storage/exam_media/` and served at `/exam-media/<file>` rather than bloating `as_exams.sqlite3`. Existing legacy databases can be migrated and compacted anytime via `python3 scripts/migrate_exam_media_to_files.py`.
- **Unified Question & Route Error Reports (`/mocktest/reports`)**:
  - Students can report bad questions directly inside CBT or Solutions; portal route errors (403/404 on mocktest, 500, unhandled exceptions) are captured automatically.
  - Both the **Admin Dashboard** and **Teacher Dashboard** show a live **Open CBT & Route Error Reports** alert panel with counts and direct **View / Resolve** links.
  - Admins and authorized teachers can filter by *Source* (Question / Route) and *Status* (Open / In Review / Resolved / Dismissed) and add a resolution note when closing an item. Restricted teachers cannot resolve global route errors.

### H. Compact Printing & Admin Selective Single-Student / Single-Teacher Print
Every printed page across the entire portal automatically applies compact A4 styling (`6mm` margins, crisp small fonts, zebra-free borders, and **zero** navbars, sidebars, scrollbars, floating buttons, pagination bars, or action buttons).

- **Selective Single-Student Print** (Admin only):
  - Available from **Students Directory** (`🖨️ Print`), **Student Dossier** (`🖨️ Selective Print`), **Admin Dashboard Search** (`🖨 Print`), and the **Fee Collection** student banner (`🖨️ Print Data`).
  - Use the checkboxes at the top before printing to pick **only** what you need: *Profile*, *Guardian & Address*, *Attendance*, *Fee Ledger*, *Offline Exams*, and *Online CBT Tests*, plus a **Compact Density** toggle (ON by default to fit maximum data on fewer A4 pages).
  - For female students, contact details stay **masked** unless you explicitly click **Reveal Contact (Audited)**, which writes a permanent audit log entry first.
- **Selective Single-Teacher Print** (Admin only):
  - Available from **Faculty Hub** (`🖨️ Print Data`) and **Faculty Payouts** (`🖨️`).
  - Toggle checkboxes for *Profile & Contact*, *Class & Subject Assignments*, *Portal Permissions*, *Attendance Record*, and *Salary & Payouts*, plus **Compact Density**.

---

---

### I. Manager & Productivity Suite
- **Classes & Batches Setup (`/admin/academic-structure`)**: Configure default monthly fee per class (auto-fills during enrollment), Hindi display names, batch timings, rooms, and seat capacity — synced automatically to registration dropdowns.
- **Fee Defaulters & Concessions (`/admin/finance/defaulters`)**: View unpaid students by Month/Class/Batch, apply % or flat sibling/merit concessions, export CSV, and send privacy-safe WhatsApp reminders.
- **Cash Register & Expenses (`/admin/finance/cash-register`)**: Reconcile fees by Cash/UPI/Bank/Card and by staff collector, record operating expenses, deduct faculty payouts, and print A4 Net Surplus closing sheets.
- **Admission Enquiries CRM (`/admin/enquiries`)**: Log walk-in/phone leads, track follow-ups due today, and convert to enrollment in 1 click.
- **Bulk Student CSV Import (`/admin/students/bulk-import`)**: Download sample CSV, preview validation errors (strict Class/Batch & duplicate username checks), commit valid rows atomically, or export the active roster.
- **Study Notes & Homework**: Share PDFs/images scoped strictly to Admin, assigned Class Teachers, and enrolled Students of that Class/Batch (`/admin/study-materials`, `/teacher/study-materials`, `/student/study-materials`).
- **CBT Weak-Topic & Question Health Insights (`/mocktest/insights`)**: Spot lowest-accuracy topics, high-skip questions, and struggling 1st-attempt students.
- **Student Mistake Notebook (`/student/mistakes`) & Progress Card (`/student/progress-card`)**: Auto-collected wrong/skipped CBT questions for revision plus printable/WhatsApp-shareable attendance, accuracy & study streak card.
- **System Diagnostics & Rolling Backups (`/admin/diagnostics`)**: Monitor DB sizes, WAL mode, backup age badge, translation parity, and run verified online backups (`scripts/backup_database.py --keep 14`).

## 3. Daily & Weekly Routine for Non-IT Managers

| Frequency | Simple Task | Where to Click |
|---|---|---|
| **Daily** | Check Pending Admissions & Open Error Reports | **Admin Dashboard** (`/admin/dashboard`) |
| **Daily** | Mark Student & Faculty Attendance | **Attendance** / **Faculty Attendance** |
| **As Needed** | Collect Fees & share WhatsApp/A4 receipt | **Fees** (3-step mobile-first form) |
| **As Needed** | Review & resolve reported CBT questions or errors | **Error Reports** (`/mocktest/reports`) |
| **Before Exams** | Generate Admit Cards, Seating Plan & Bench Slips | **Offline Exams** |
| **Weekly** | Back up your databases to Google Drive / USB | Run `python scripts/backup_database.py` |
| **Start of Term** | Update session, promote classes, review teacher permissions | **Setup Wizard**, **Promotion**, **Faculty Hub** |

---

## 4. Security & Privacy Tips

1. Use a **unique, strong Admin password** (at least 8–12 characters) and never share it with staff — give teachers their own **Faculty** accounts with only the permissions they need.
2. Keep **Female Candidate Privacy Protection** respected — only use **Reveal Contact (Audited)** when strictly required.
3. Keep regular backups of `storage/` (via `scripts/backup_database.py`) in a safe offline/cloud location outside the server.
4. When a teacher leaves the institute, change their status to **Inactive** or **Left** in **Faculty Hub** — their login session is blocked automatically.
5. Never expose `config/secrets.cfg`, `.secret_key`, or raw database files publicly.

---

## 5. Frequently Asked Questions (Non-IT FAQ)

- **Can I delete a single wrong question from a mock test without re-uploading the whole paper?**  
  Yes! Open **Mock Tests → Manage**, click **Edit** on the test, and click **Delete** beside that question. You can also delete wrong questions during **Stage 2 Preview** before seeding.
- **What happens if I upload a JSON paper file by mistake?**  
  Nothing is added to the database until you review the preview screen and explicitly click **Seed Test to Database**. Just refresh or click Clear if you picked the wrong file.
- **How do I clean up unfinished Guest test attempts?**  
  You don't have to! Any paused/unfinished **Guest** attempt older than **7 days** is automatically removed from the database.
- **I printed a page and only got 10 rows per page with giant whitespace. Why?**  
  All portal print views now default to compact `6mm` A4 margins with navbars/buttons hidden. In your browser's Print dialog, make sure **Scale** is `100%` (or *Default*) and **Margins** is set to *Default* or *Minimum*.
- **Can a teacher delete a full mock test?**  
  No — permanent mock test deletion is strictly **Admin-only**.
- **My fee update screen used to show two cramped columns on my phone. Is that fixed?**  
  Yes! All grids and forms across the portal now stack neatly into a single column on phones and tablets, and the Fee Update page uses a clean step-by-step layout with large tap pills.
