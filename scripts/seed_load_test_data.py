#!/usr/bin/env python3
"""
Fast, idempotent load-testing & demonstration data seeder for Coaching Management Portal.

Safely populates:
  - 1,050+ active Students (5-digit TEXT YYNNN admission numbers, ~48% Female for privacy testing)
  - 55+ active Faculty/Teachers
  - 60 Paid Fee Receipts (Male & Female students) + 120 Attendance records
  - 1 Offline Classroom Exam with 4 subjects
  - 5 Published Bilingual CBT Mock Tests (~105 rich questions across BSSC, BPSC, BPSSC, CSBC, Banking)
    plus 3 realistic peer submitted attempts on Test #1 so Rank Predictor & Topper Comparison work live.

Preserves all existing Admins, Developers, Settings, and user records.
Usage:
    python3 scripts/seed_load_test_data.py --students 1050 --teachers 55
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import random
import secrets
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.security import hash_password
from app.database.schema import get_db_connection, init_db
from exam_system.database.connection import get_exam_db_connection
from exam_system.database.migrations import init_exam_db

MALE_FIRST = [
    "Aarav", "Rohan", "Aditya", "Rahul", "Vishal", "Harsh", "Ankit", "Saurabh", "Aman", "Nitish",
    "Deepak", "Pankaj", "Vikash", "Manish", "Gaurav", "Ashish", "Sumit", "Vivek", "Prashant", "Shubham",
    "Ritesh", "Kunal", "Nikhil", "Rishabh", "Abhishek", "Suraj", "Chandan", "Ravi", "Rajesh", "Sanjeev",
]
FEMALE_FIRST = [
    "Ananya", "Priya", "Riya", "Simran", "Kajal", "Neha", "Puja", "Aarti", "Shruti", "Khushi",
    "Nandini", "Divya", "Sneha", "Pallavi", "Soni", "Kavita", "Muskan", "Anjali", "Komal", "Suman",
    "Swati", "Roshni", "Megha", "Nikita", "Archana", "Shikha", "Priyanka", "Sakshi", "Ragini", "Tanya",
]
LAST_NAMES = [
    "Kumar", "Singh", "Verma", "Sharma", "Gupta", "Jha", "Yadav", "Chaudhary", "Mishra", "Sinha",
    "Sahani", "Thakur", "Roy", "Prasad", "Tiwari", "Pandey", "Mahto", "Mandal", "Das", "Verma",
]
FATHER_FIRST = [
    "Ramesh", "Suresh", "Mahesh", "Rajendra", "Dinesh", "Santosh", "Ashok", "Binod", "Sunil", "Manoj",
    "Birendra", "Umesh", "Naresh", "Devendra", "Vijay", "Sanjay", "Rakesh", "Kishore", "Shankar", "Mohan",
]
MOTHER_FIRST = [
    "Sunita", "Anita", "Kavita", "Meena", "Geeta", "Sita", "Rekha", "Pushpa", "Asha", "Usha",
    "Kiran", "Babita", "Poonam", "Lakshmi", "Savitri", "Mamta", "Nirmala", "Sadhna", "Renu", "Sudha",
]
VILLAGES = [
    ("Banwaripur", "Banwaripur", "Teghra", "Begusarai"),
    ("Barauni", "Barauni", "Barauni", "Begusarai"),
    ("Teghra", "Teghra", "Teghra", "Begusarai"),
    ("Bachhwara", "Bachhwara", "Bachhwara", "Begusarai"),
    ("Ballia", "Ballia", "Ballia", "Begusarai"),
    ("Dalsinghsarai", "Dalsinghsarai", "Dalsinghsarai", "Samastipur"),
    ("Samastipur", "Samastipur", "Samastipur", "Samastipur"),
    ("Khagaria", "Khagaria", "Khagaria", "Khagaria"),
    ("Mokama", "Mokama", "Mokama", "Patna"),
    ("Hajipur", "Hajipur", "Hajipur", "Vaishali"),
]
CLASSES = ["Class 9", "Class 10", "Class 11", "Class 12", "BSSC CGL", "BPSC Prelims", "Bihar Police", "SSC GD"]
BATCHES = ["Morning", "Afternoon", "Evening"]
SUBJECTS = [
    "Mathematics", "General Science", "Reasoning", "Hindi", "English", "Bihar GK",
    "History", "Polity", "Geography", "Current Affairs", "Physics", "Chemistry",
]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _svg_data_uri(svg: str) -> str:
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode("ascii")


def _allocate_adm_numbers(existing: set[str], count: int) -> List[str]:
    out: List[str] = []
    # Prefer YYNNN: 26001..26999, then 25001..25999, then 24001..24999
    for prefix in ("26", "25", "24", "27"):
        for seq in range(1, 1000):
            if len(out) >= count:
                return out
            cand = f"{prefix}{seq:03d}"
            if cand not in existing:
                existing.add(cand)
                out.append(cand)
    return out


def seed_main_db(target_students: int, target_teachers: int) -> Dict[str, Any]:
    init_db()
    conn = get_db_connection()
    rng = random.Random(20261226)
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    try:
        existing_students = int(conn.execute("SELECT COUNT(*) FROM students").fetchone()[0])
        existing_teachers = int(conn.execute("SELECT COUNT(*) FROM teachers").fetchone()[0])
        used_adm = {
            str(r[0]).strip()
            for r in conn.execute("SELECT admission_number FROM students WHERE admission_number IS NOT NULL AND admission_number != ''").fetchall()
        }
        used_adm.update(
            str(r[0]).strip()
            for r in conn.execute("SELECT admission_number FROM admission_number_ledger").fetchall()
        )
        used_stu_un = {str(r[0]).strip().lower() for r in conn.execute("SELECT username FROM students").fetchall()}
        used_tch_un = {str(r[0]).strip().lower() for r in conn.execute("SELECT username FROM teachers").fetchall()}

        need_stu = max(0, target_students - existing_students)
        need_tch = max(0, target_teachers - existing_teachers)

        adm_pool = _allocate_adm_numbers(used_adm, need_stu)
        stu_pw_hash = hash_password("Student@2026")
        tch_pw_hash = hash_password("Teacher@2026")

        # Track highest roll per (class, batch)
        roll_max: Dict[Tuple[str, str], int] = {}
        for r in conn.execute("SELECT school_class, batch, roll_number FROM students").fetchall():
            key = (str(r[0] or ""), str(r[1] or ""))
            try:
                rv = int(str(r[2] or "0").strip())
                if rv > roll_max.get(key, 0):
                    roll_max[key] = rv
            except ValueError:
                pass

        # Bulk insert Students
        stu_rows = []
        ledger_rows = []
        for idx in range(len(adm_pool)):
            adm = adm_pool[idx]
            is_female = (idx % 100) < 48
            fn = rng.choice(FEMALE_FIRST if is_female else MALE_FIRST)
            ln = rng.choice(LAST_NAMES)
            name = f"{fn} {ln}".upper()
            gender = "Female" if is_female else "Male"
            father = f"{rng.choice(FATHER_FIRST)} {ln}".upper()
            mother = f"{rng.choice(MOTHER_FIRST)} DEVI".upper()
            yr = rng.randint(2004, 2011)
            mo = rng.randint(1, 12)
            dy = rng.randint(1, 28)
            dob = f"{yr:04d}-{mo:02d}-{dy:02d}"
            is_minor = 1 if yr >= 2009 else 0
            # Realistic 10-digit demo numbers
            phone = f"{rng.choice(['6','7','8','9'])}{rng.randint(100000000, 999999999)}"
            ephone = f"{rng.choice(['6','7','8','9'])}{rng.randint(100000000, 999999999)}"
            un = f"s{adm}"
            while un.lower() in used_stu_un:
                un = f"s{adm}_{rng.randint(10, 99)}"
            used_stu_un.add(un.lower())
            email = f"{un}@example.edu.in"
            cls = CLASSES[idx % len(CLASSES)]
            bch = BATCHES[idx % len(BATCHES)]
            rk = (cls, bch)
            roll_max[rk] = roll_max.get(rk, 0) + 1
            roll_no = str(roll_max[rk])
            vil, po, ps, dist = rng.choice(VILLAGES)
            pin = str(851100 + rng.randint(1, 140))
            fee_amt = 600.0 if cls in ("Class 9", "Class 10") else (800.0 if cls in ("Class 11", "Class 12") else 1000.0)
            stu_rows.append((
                un, stu_pw_hash, email, name, father, mother, dob, gender, phone, ephone,
                roll_no, adm, "2026-27", bch, cls, "General", fee_amt, f"2026-{rng.randint(1,6):02d}-{rng.randint(1,25):02d}",
                vil, po, ps, ps, dist, dist, "Bihar", "India", pin,
                "Active", "LoadSeeder", "Admin", is_minor, "Recorded" if is_minor else "Not Required",
                now_str, now_str, 1, 1,
            ))
            ledger_rows.append((1, adm, "assigned", None, None, now_str, now_str))

        if stu_rows:
            conn.executemany(
                """
                INSERT INTO students (
                    username, password_hash, email, name, father_name, mother_name, dob, gender,
                    phone, emergency_phone, roll_number, admission_number, academic_session, batch,
                    school_class, stream, monthly_fee, admission_date, address_line, post_office,
                    police_station, city_block, subdivision, district, state, country, postal_code,
                    status, approved_by_name, approved_by_role, is_minor, guardian_consent_status,
                    created_at, updated_at, tenant_id, branch_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                stu_rows,
            )
            conn.executemany(
                """
                INSERT OR IGNORE INTO admission_number_ledger (
                    tenant_id, admission_number, state, pending_registration_id, student_id, reserved_at_utc, updated_at_utc
                ) VALUES (?,?,?,?,?,?,?)
                """,
                ledger_rows,
            )
            # Keep admission_number_ledger.student_id linked
            conn.execute(
                """
                UPDATE admission_number_ledger
                SET student_id = (SELECT s.id FROM students s WHERE s.admission_number = admission_number_ledger.admission_number LIMIT 1)
                WHERE student_id IS NULL
                """
            )
            # Sync admission_sequences cleanly without assuming unique constraint columns
            max_26 = 0
            for r in conn.execute("SELECT admission_number FROM students WHERE admission_number LIKE '26%'").fetchall():
                try:
                    v = int(str(r[0])[2:])
                    if v > max_26:
                        max_26 = v
                except ValueError:
                    pass
            seq_row = conn.execute(
                "SELECT last_seq FROM admission_sequences WHERE tenant_id = 1 AND prefix = '26' LIMIT 1"
            ).fetchone()
            if seq_row:
                conn.execute(
                    "UPDATE admission_sequences SET last_seq = MAX(last_seq, ?) WHERE tenant_id = 1 AND prefix = '26'",
                    (max_26,),
                )
            else:
                conn.execute(
                    "INSERT INTO admission_sequences (tenant_id, branch_code, academic_year, prefix, last_seq) VALUES (1, 'MAIN', '2026', '26', ?)",
                    (max_26,),
                )

        # Bulk insert Teachers
        tch_rows = []
        t_seq = 1
        while len(tch_rows) < need_tch:
            un = f"fac_{t_seq:03d}"
            t_seq += 1
            if un.lower() in used_tch_un:
                continue
            used_tch_un.add(un.lower())
            is_f = (len(tch_rows) % 3) == 0
            fn = rng.choice(FEMALE_FIRST if is_f else MALE_FIRST)
            ln = rng.choice(LAST_NAMES)
            full_name = f"{'Ms.' if is_f else 'Mr.'} {fn} {ln}"
            subj = SUBJECTS[len(tch_rows) % len(SUBJECTS)]
            phone = f"{rng.choice(['6','7','8','9'])}{rng.randint(100000000, 999999999)}"
            can_mock = 1 if len(tch_rows) < 20 else 0
            tch_rows.append((
                un, tch_pw_hash, full_name, "Female" if is_f else "Male", phone, f"{un}@example.edu.in",
                subj, rng.choice(["M.Sc.", "M.A.", "B.Tech", "M.Ed.", "Ph.D."]),
                CLASSES[len(tch_rows) % len(CLASSES)], BATCHES[len(tch_rows) % len(BATCHES)],
                "2026-01-10", rng.choice([18000.0, 22000.0, 25000.0, 30000.0]),
                "Active", "LoadSeeder", now_str, 1,
                1, 1, 1, 1, 1, can_mock, 1,
                now_str, now_str, 1, 1,
            ))

        if tch_rows:
            conn.executemany(
                """
                INSERT INTO teachers (
                    username, password_hash, full_name, gender, phone, email, subject, qualification,
                    classes_assigned, batches_assigned, joining_date, salary_amount, status,
                    approved_by, approved_at, profile_completed,
                    can_add_student, can_edit_student, can_approve_admissions, can_update_fees,
                    can_manage_exams, can_manage_mock_tests, can_post_notices,
                    created_at, updated_at, tenant_id, branch_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                tch_rows,
            )

        # Seed 60 Paid Fee Receipts if fewer than 60 exist (mix of Male & Female students for privacy verification!)
        cur_fees = int(conn.execute("SELECT COUNT(*) FROM fees").fetchone()[0])
        if cur_fees < 60:
            sample_stu = conn.execute(
                "SELECT id, monthly_fee, batch FROM students WHERE status='Active' ORDER BY id ASC LIMIT 60"
            ).fetchall()
            cur_month = datetime.now(timezone.utc).strftime("%B %Y")
            fee_rows = []
            for idx, sr in enumerate(sample_stu, start=1):
                amt = float(sr[1] or 800.0)
                fee_rows.append((
                    int(sr[0]), cur_month, amt, amt, 0.0, "Paid", today_str,
                    f"LD-RCPT-{idx:04d}", "", cur_month, amt, secrets.token_hex(12),
                    rng.choice(["Cash", "UPI", "Online"]), "Load test receipt",
                    "LoadSeeder", "Admin", "Admin", 1, now_str, now_str, 1, 1,
                ))
            conn.executemany(
                """
                INSERT OR IGNORE INTO fees (
                    student_id, month_year, amount, tuition_fee, bus_fee, status, payment_date,
                    receipt_no, receipt_group_id, covered_months, combined_total, verify_token,
                    payment_mode, notes, updated_by, updated_by_role, collected_by_role, collected_by_id,
                    updated_at, created_at, tenant_id, branch_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                fee_rows,
            )

        # Seed 120 recent attendance records if fewer than 100 exist
        cur_att = int(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0])
        if cur_att < 100:
            sample_stu_att = conn.execute("SELECT id, batch FROM students WHERE status='Active' ORDER BY id ASC LIMIT 120").fetchall()
            att_rows = [
                (int(sr[0]), today_str, rng.choice(["Present", "Present", "Present", "Absent", "Leave"]), sr[1] or "Morning", "", "LoadSeeder", 1, now_str, now_str, 1)
                for sr in sample_stu_att
            ]
            conn.executemany(
                """
                INSERT OR IGNORE INTO attendance (
                    student_id, att_date, status, batch, remark, marked_by_teacher, marked_by_teacher_id,
                    created_at, updated_at, tenant_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                att_rows,
            )

        # Seed 1 Offline Classroom Exam with 4 subjects
        ex_row = conn.execute("SELECT id FROM exams WHERE name = 'Half-Yearly Evaluation Exam 2026'").fetchone()
        if not ex_row:
            cur = conn.execute(
                """
                INSERT INTO exams (
                    name, exam_type, academic_session, exam_date, exam_end_date,
                    target_class, target_classes, target_batch, seating_mode, gender_policy,
                    shuffle_seed, seating_locked, default_max_marks, pass_percentage,
                    status, admit_cards_released, results_published, created_by, created_at, tenant_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    "Half-Yearly Evaluation Exam 2026", "Half-Yearly", "2026-27", today_str, today_str,
                    "All", "Class 9,Class 10,Class 11,Class 12", "All", "random", "separate",
                    2026, 0, 100.0, 33.0, "Active", 1, 0, "LoadSeeder", now_str, 1,
                ),
            )
            eid = int(cur.lastrowid)
            t_ids = [int(r[0]) for r in conn.execute("SELECT id FROM teachers ORDER BY id ASC LIMIT 4").fetchall()]
            subs = [
                ("Mathematics", "09:30", "12:30", "Room 101"),
                ("General Science", "09:30", "12:30", "Room 102"),
                ("Hindi", "13:30", "16:30", "Room 101"),
                ("English", "13:30", "16:30", "Room 102"),
            ]
            for si, (sname, st, et, rm) in enumerate(subs):
                tid = t_ids[si % len(t_ids)] if t_ids else None
                conn.execute(
                    "INSERT INTO exam_subjects (exam_id, subject_name, exam_date, start_time, end_time, room_no, max_marks, pass_marks, assigned_teacher_id, sort_order) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (eid, sname, today_str, st, et, rm, 100.0, 33.0, tid, si + 1),
                )

        conn.commit()
        return {
            "total_students": int(conn.execute("SELECT COUNT(*) FROM students").fetchone()[0]),
            "female_students": int(conn.execute("SELECT COUNT(*) FROM students WHERE LOWER(gender)='female'").fetchone()[0]),
            "total_teachers": int(conn.execute("SELECT COUNT(*) FROM teachers").fetchone()[0]),
            "total_fees": int(conn.execute("SELECT COUNT(*) FROM fees").fetchone()[0]),
            "total_attendance": int(conn.execute("SELECT COUNT(*) FROM attendance").fetchone()[0]),
            "total_exams": int(conn.execute("SELECT COUNT(*) FROM exams").fetchone()[0]),
        }
    finally:
        conn.close()


def _build_question_bank_pack() -> List[Dict[str, Any]]:
    passage_en = (
        "Directions (Q1–Q5): Read the passage carefully. Over the past decade, digital public infrastructure "
        "in India has reshaped how students prepare for competitive examinations. Low-cost smartphones, affordable "
        "mobile data, and instant UPI payments enabled rural coaching centres to deploy bilingual computer-based tests "
        "with transparent analytics, automated seating plans, and QR-verified fee receipts."
    )
    passage_hi = (
        "निर्देश (प्रश्न 1–5): गद्यांश को ध्यानपूर्वक पढ़ें। पिछले दशक में भारत में डिजिटल सार्वजनिक अवसंरचना ने "
        "प्रतियोगी परीक्षाओं की तैयारी के तरीके को बदल दिया है। सस्ते स्मार्टफोन, किफायती मोबाइल डेटा और त्वरित UPI भुगतान ने "
        "ग्रामीण कोचिंग संस्थानों को द्विभाषी CBT मॉक टेस्ट, पारदर्शी विश्लेषण और QR-सत्यापित शुल्क रसीदें प्रदान करने में सक्षम बनाया है।"
    )
    seating_en = (
        "Directions (Seating Puzzle): Eight friends A, B, C, D, E, F, G, and H sit around a circular table facing the centre. "
        "A sits second to the right of C. B sits opposite A. D is an immediate neighbour of B and E. "
        "F sits third to the left of E. G is not an immediate neighbour of C."
    )
    seating_hi = (
        "निर्देश (बैठक व्यवस्था): आठ मित्र A, B, C, D, E, F, G और H केंद्र की ओर मुख करके एक वृत्ताकार मेज के चारों ओर बैठे हैं। "
        "A, C के दाएँ दूसरे स्थान पर बैठा है। B, A के विपरीत बैठा है। D, B और E का निकटतम पड़ोसी है। F, E के बाएँ तीसरे स्थान पर है।"
    )
    tri_svg = _svg_data_uri(
        '<svg xmlns="http://www.w3.org/2000/svg" width="220" height="120" viewBox="0 0 220 120">'
        '<rect width="220" height="120" fill="#ffffff"/>'
        '<polygon points="30,98 180,98 30,22" fill="#e0e7ff" stroke="#4f46e5" stroke-width="2.5"/>'
        '<rect x="30" y="84" width="14" height="14" fill="none" stroke="#4f46e5" stroke-width="2"/>'
        '<text x="98" y="114" font-size="13" font-family="sans-serif" fill="#1e293b">Base = 4 cm</text>'
        '<text x="8" y="64" font-size="12" font-family="sans-serif" fill="#1e293b">3</text>'
        '<text x="112" y="52" font-size="13" font-family="sans-serif" fill="#dc2626">H = ?</text></svg>'
    )
    match_table_en = json.dumps({
        "headers": ["List I (River)", "List II (State / Region)"],
        "rows": [["1. Kosi", "a. Bihar"], ["2. Narmada", "b. Madhya Pradesh"], ["3. Godavari", "c. Maharashtra"]],
    })
    match_table_hi = json.dumps({
        "headers": ["सूची I (नदी)", "सूची II (राज्य)"],
        "rows": [["1. कोसी", "a. बिहार"], ["2. नर्मदा", "b. मध्य प्रदेश"], ["3. गोदावरी", "c. महाराष्ट्र"]],
    })

    # Core GK / Science / Math / Reasoning questions (bilingual)
    gk_pool = [
        ("What is the capital of Bihar?", "बिहार की राजधानी क्या है?", "Patna", "पटना", "Gaya", "गया", "Muzaffarpur", "मुजफ्फरपुर", "Bhagalpur", "भागलपुर", "A", "Patna is the capital and largest city of Bihar.", "पटना बिहार की राजधानी और सबसे बड़ा शहर है।", "Bihar GK", "Bihar Geography"),
        ("Who founded the Maurya Empire?", "मौर्य साम्राज्य की स्थापना किसने की थी?", "Ashoka", "अशोक", "Chandragupta Maurya", "चंद्रगुप्त मौर्य", "Bindusara", "बिंदुसार", "Bimbisara", "बिंबिसार", "B", "Chandragupta Maurya founded the Maurya Empire in 322 BCE.", "चंद्रगुप्त मौर्य ने 322 ईसा पूर्व में मौर्य साम्राज्य की स्थापना की थी।", "History", "Ancient India"),
        ("Which river is known as the 'Sorrow of Bihar'?", "किस नदी को 'बिहार का शोक' कहा जाता है?", "Ganga", "गंगा", "Son", "सोन", "Kosi", "कोसी", "Gandak", "गंडक", "C", "The Kosi River frequently shifts its course causing severe floods.", "कोसी नदी मार्ग बदलने और बाढ़ के कारण बिहार का शोक कहलाती है।", "Bihar GK", "Rivers of Bihar"),
        ("Which Article of the Indian Constitution abolishes untouchability?", "भारतीय संविधान का कौन सा अनुच्छेद अस्पृश्यता का उन्मूलन करता है?", "Article 15", "अनुच्छेद 15", "Article 16", "अनुच्छेद 16", "Article 17", "अनुच्छेद 17", "Article 18", "अनुच्छेद 18", "C", "Article 17 abolishes untouchability and forbids its practice.", "अनुच्छेद 17 अस्पृश्यता का अंत करता है।", "Polity", "Fundamental Rights"),
        ("SI unit of electric current is:", "विद्युत धारा का SI मात्रक क्या है?", "Volt", "वोल्ट", "Ampere", "एम्पियर", "Ohm", "ओम", "Watt", "वाट", "B", "Electric current is measured in Amperes (A).", "विद्युत धारा को एम्पियर (A) में मापा जाता है।", "General Science", "Electricity"),
        ("The ancient university of Nalanda is located in which state?", "प्राचीन नालंदा विश्वविद्यालय किस राज्य में स्थित है?", "Uttar Pradesh", "उत्तर प्रदेश", "Jharkhand", "झारखंड", "Bihar", "बिहार", "Odisha", "ओडिशा", "C", "Nalanda is located in present-day Bihar.", "नालंदा वर्तमान बिहार राज्य में स्थित है।", "Bihar GK", "Ancient Universities"),
        ("Which gas is most abundant in Earth's atmosphere?", "पृथ्वी के वायुमंडल में सबसे अधिक मात्रा में कौन सी गैस है?", "Oxygen", "ऑक्सीजन", "Carbon dioxide", "कार्बन डाइऑक्साइड", "Nitrogen", "नाइट्रोजन", "Argon", "आर्गन", "C", "Nitrogen makes up about 78% of Earth's atmosphere.", "वायुमंडल में नाइट्रोजन लगभग 78% होती है।", "General Science", "Atmosphere"),
        ("Who is known as the Father of the Indian Constitution?", "भारतीय संविधान का जनक किसे कहा जाता है?", "Dr. Rajendra Prasad", "डॉ. राजेंद्र प्रसाद", "Dr. B.R. Ambedkar", "डॉ. भीमराव अंबेडकर", "Jawaharlal Nehru", "जवाहरलाल नेहरू", "Sardar Patel", "सरदार पटेल", "B", "Dr. B.R. Ambedkar chaired the Drafting Committee.", "डॉ. भीमराव अंबेडकर प्रारूप समिति के अध्यक्ष थे।", "Polity", "Constitution"),
        ("Which planet is known as the Red Planet?", "किस ग्रह को लाल ग्रह कहा जाता है?", "Venus", "शुक्र", "Mars", "मंगल", "Jupiter", "बृहस्पति", "Mercury", "बुध", "B", "Iron oxide on Mars gives it a reddish appearance.", "आयरन ऑक्साइड की उपस्थिति के कारण मंगल लाल दिखता है।", "Geography", "Solar System"),
        ("Patthar ki Masjid in Patna was built by:", "पटना में पत्थर की मस्जिद का निर्माण किसने करवाया था?", "Firoz Shah Tughlaq", "फिरोज शाह तुगलक", "Parvez Shah", "परवेज शाह", "Aurangzeb", "औरंगजेब", "Sher Shah Suri", "शेर शाह सूरी", "B", "Built in 1621 by Mughal prince Parvez Shah, son of Jahangir.", "इसे 1621 में जहांगीर के बेटे परवेज शाह ने बनवाया था।", "Bihar GK", "Bihar Monuments"),
        ("Chemical formula of Common Salt is:", "साधारण नमक का रासायनिक सूत्र क्या है?", "NaOH", "NaOH", "HCl", "HCl", "NaCl", "NaCl", "KCl", "KCl", "C", "Sodium Chloride (NaCl) is common table salt.", "सोडियम क्लोराइड (NaCl) साधारण नमक है।", "General Science", "Chemistry Basics"),
        ("First President of India, Dr. Rajendra Prasad, belonged to:", "भारत के प्रथम राष्ट्रपति डॉ. राजेंद्र प्रसाद किस राज्य से थे?", "Bihar", "बिहार", "Bengal", "बंगाल", "Punjab", "पंजाब", "Gujarat", "गुजरात", "A", "Born in Ziradei, Siwan district, Bihar.", "उनका जन्म बिहार के सीवान जिले के जीरादेई में हुआ था।", "Bihar GK", "Personalities"),
        ("Solve for x: $2x + 5 = 17$", "$2x + 5 = 17$ में $x$ का मान ज्ञात करें:", "5", "5", "6", "6", "7", "7", "8", "8", "B", "$2x = 12 \\Rightarrow x = 6$.", "$2x = 12 \\Rightarrow x = 6$.", "Mathematics", "Linear Equations"),
        ("If $a^2 - b^2 = (a-b)(a+b)$, find $52^2 - 48^2$:", "यदि $a^2 - b^2 = (a-b)(a+b)$, तो $52^2 - 48^2$ का मान:", "200", "200", "300", "300", "400", "400", "500", "500", "C", "$(52-48)(52+48) = 4 \\times 100 = 400$.", "$(52-48)(52+48) = 4 \\times 100 = 400$.", "Mathematics", "Algebra"),
        ("What is the square root of $\\frac{144}{25}$?", "$\\frac{144}{25}$ का वर्गमूल क्या होगा?", "12/5", "12/5", "14/5", "14/5", "12/25", "12/25", "6/5", "6/5", "A", "$\\sqrt{144/25} = 12/5 = 2.4$.", "$\\sqrt{144/25} = 12/5 = 2.4$.", "Mathematics", "Square Roots"),
        ("Simple Interest on ₹1000 at 10% per annum for 2 years is:", "₹1000 पर 10% वार्षिक दर से 2 वर्ष का साधारण ब्याज:", "₹100", "₹100", "₹150", "₹150", "₹200", "₹200", "₹250", "₹250", "C", "$SI = \\frac{1000 \\times 10 \\times 2}{100} = 200$.", "$SI = \\frac{1000 \\times 10 \\times 2}{100} = 200$.", "Mathematics", "Simple Interest"),
        ("Find the next number in series: 2, 6, 12, 20, 30, ?", "श्रृंखला में अगली संख्या ज्ञात करें: 2, 6, 12, 20, 30, ?", "36", "36", "40", "40", "42", "42", "44", "44", "C", "Differences are +4, +6, +8, +10, +12 -> 42.", "अंतर +4, +6, +8, +10, +12 है -> 42।", "Reasoning", "Number Series"),
        ("Which is the longest river flowing entirely in India?", "पूर्णतः भारत में बहने वाली सबसे लंबी नदी कौन सी है?", "Ganga", "गंगा", "Godavari", "गोदावरी", "Yamuna", "यमुना", "Kaveri", "कावेरी", "A", "The Ganga flows over 2,500 km.", "गंगा नदी लगभग 2,525 किमी लंबी है।", "Geography", "Indian Rivers"),
    ]

    qs: List[Dict[str, Any]] = []
    # 5 Passage questions
    passage_qs = [
        ("What enabled rural coaching centres to deploy bilingual CBT tests?", "ग्रामीण कोचिंग संस्थानों को द्विभाषी CBT टेस्ट शुरू करने में किसने सक्षम बनाया?", "Digital public infrastructure", "डिजिटल सार्वजनिक अवसंरचना", "Imported servers", "आयातित सर्वर", "Paper printing", "कागज मुद्रण", "Only TV channels", "केवल टीवी चैनल", "A", "Sentence 1–2 explicitly credit digital public infrastructure, smartphones, data & UPI.", "गद्यांश में डिजिटल सार्वजनिक अवसंरचना, स्मार्टफोन, डेटा व UPI का उल्लेख है।"),
        ("Which payment mode is mentioned in the passage?", "गद्यांश में किस भुगतान प्रणाली का उल्लेख है?", "Wire transfer", "वायर ट्रांसफर", "UPI payments", "UPI भुगतान", "Gold coins", "सोने के सिक्के", "Cheque only", "केवल चेक", "B", "Instant UPI payments are directly mentioned.", "त्वरित UPI भुगतान का सीधा उल्लेख है।"),
        ("How are fee receipts verified according to the passage?", "गद्यांश के अनुसार शुल्क रसीदें कैसे सत्यापित होती हैं?", "Postal mail", "डाक द्वारा", "QR verification", "QR सत्यापन", "Newspaper ad", "अखबार विज्ञापन", "Telephone", "टेलीफोन", "B", "Passage mentions QR-verified fee receipts.", "गद्यांश में QR-सत्यापित शुल्क रसीदों का उल्लेख है।"),
        ("What type of seating plans are highlighted?", "गद्यांश में किस प्रकार की बैठक योजना का उल्लेख है?", "Manual only", "केवल मैनुअल", "Automated seating plans", "स्वचालित बैठक योजना", "None", "कोई नहीं", "Random lottery", "यादृच्छिक लॉटरी", "B", "Automated seating plans are stated directly.", "स्वचालित बैठक योजना का स्पष्ट उल्लेख है।"),
        ("What language support is provided in the CBT tests?", "CBT टेस्ट में किस भाषा समर्थन का उल्लेख है?", "Only English", "केवल अंग्रेजी", "Only French", "केवल फ्रेंच", "Bilingual", "द्विभाषी", "Latin", "लैटिन", "C", "The passage highlights bilingual computer-based tests.", "गद्यांश में द्विभाषी CBT टेस्ट का उल्लेख है।"),
    ]
    for p in passage_qs:
        qs.append({
            "type": "passage", "group": "passage", "passage": f"{passage_en}|||{passage_hi}",
            "en": p[0], "hi": p[1], "opts": [(p[2], p[3]), (p[4], p[5]), (p[6], p[7]), (p[8], p[9])],
            "ans": p[10], "exp_en": p[11], "exp_hi": p[12], "subj": "Comprehension", "chapter": "Unseen Passage",
            "math": 0, "img": "", "tbl_en": "", "tbl_hi": "",
        })

    # Core pool
    for g in gk_pool:
        qs.append({
            "type": "single_mcq", "group": "core", "passage": "",
            "en": g[0], "hi": g[1], "opts": [(g[2], g[3]), (g[4], g[5]), (g[6], g[7]), (g[8], g[9])],
            "ans": g[10], "exp_en": g[11], "exp_hi": g[12], "subj": g[13], "chapter": g[14],
            "math": 1 if "$" in g[0] else 0, "img": "", "tbl_en": "", "tbl_hi": "",
        })

    # 1 Diagram SVG Math question
    qs.append({
        "type": "image_mcq", "group": "core", "passage": "",
        "en": "In the right-angled triangle diagram shown, base = 4 cm and perpendicular = 3 cm. Find hypotenuse $H$:",
        "hi": "दिए गए समकोण त्रिभुज आरेख में आधार = 4 सेमी और लंब = 3 सेमी है। कर्ण $H$ ज्ञात करें:",
        "opts": [("4 cm", "4 सेमी"), ("5 cm", "5 सेमी"), ("6 cm", "6 सेमी"), ("7 cm", "7 सेमी")],
        "ans": "B", "exp_en": "By Pythagoras theorem: $H = \\sqrt{3^2 + 4^2} = \\sqrt{25} = 5$ cm.",
        "exp_hi": "पाइथागोरस प्रमेय से: $H = \\sqrt{3^2 + 4^2} = 5$ सेमी।",
        "subj": "Mathematics", "chapter": "Geometry", "math": 1, "img": tri_svg, "tbl_en": "", "tbl_hi": "",
    })

    # 1 Match the Following Table question
    qs.append({
        "type": "match_following", "group": "core", "passage": "",
        "en": "Match List I (Rivers) with List II (States) given in the table:",
        "hi": "तालिका में दी गई सूची I (नदियाँ) का मिलान सूची II (राज्यों) से करें:",
        "opts": [("1-a, 2-b, 3-c", "1-a, 2-b, 3-c"), ("1-b, 2-a, 3-c", "1-b, 2-a, 3-c"), ("1-c, 2-b, 3-a", "1-c, 2-b, 3-a"), ("1-a, 2-c, 3-b", "1-a, 2-c, 3-b")],
        "ans": "A", "exp_en": "Kosi -> Bihar, Narmada -> Madhya Pradesh, Godavari -> Maharashtra.",
        "exp_hi": "कोसी -> बिहार, नर्मदा -> मध्य प्रदेश, गोदावरी -> महाराष्ट्र।",
        "subj": "Geography", "chapter": "Indian Rivers", "math": 0, "img": "", "tbl_en": match_table_en, "tbl_hi": match_table_hi,
    })

    # 5 Seating Puzzle questions for Banking test
    seating_qs = [
        ("Who sits immediately opposite A around the circular table?", "वृत्ताकार मेज पर A के ठीक विपरीत कौन बैठा है?", "B", "B", "C", "C", "D", "D", "E", "E", "A", "Given directly: B sits opposite A.", "सीधे दिया गया है: B, A के विपरीत बैठा है।"),
        ("Who is an immediate neighbour of both B and E?", "B और E दोनों का निकटतम पड़ोसी कौन है?", "A", "A", "C", "C", "D", "D", "F", "F", "C", "Given directly: D is an immediate neighbour of B and E.", "दिया गया है: D, B और E का निकटतम पड़ोसी है।"),
        ("How many friends sit around the circular table?", "वृत्ताकार मेज के चारों ओर कुल कितने मित्र बैठे हैं?", "6", "6", "7", "7", "8", "8", "9", "9", "C", "Eight friends A through H.", "कुल आठ मित्र A से H तक हैं।"),
        ("Which direction are all eight friends facing?", "सभी आठ मित्र किस दिशा की ओर मुख करके बैठे हैं?", "Centre", "केंद्र", "Outside", "बाहर", "North", "उत्तर", "South", "दक्षिण", "A", "All friends face the centre.", "सभी मित्र केंद्र की ओर मुख किए हैं।"),
        ("F sits third to the left of which friend?", "F किस मित्र के बाएँ तीसरे स्थान पर बैठा है?", "A", "A", "C", "C", "E", "E", "G", "G", "C", "Given directly: F sits third to the left of E.", "दिया गया है: F, E के बाएँ तीसरे स्थान पर बैठा है।"),
    ]
    for s in seating_qs:
        qs.append({
            "type": "passage", "group": "seating", "passage": f"{seating_en}|||{seating_hi}",
            "en": s[0], "hi": s[1], "opts": [(s[2], s[3]), (s[4], s[5]), (s[6], s[7]), (s[8], s[9])],
            "ans": s[10], "exp_en": s[11], "exp_hi": s[12], "subj": "Reasoning", "chapter": "Seating Arrangement",
            "math": 0, "img": "", "tbl_en": "", "tbl_hi": "",
        })
    return qs


def seed_exam_db() -> Dict[str, Any]:
    init_exam_db()
    conn = get_exam_db_connection()
    now_iso = _utc_now_iso()
    try:
        pack = _build_question_bank_pack()
        test_defs = [
            ("BSSC CGL-4 Combined Prelims Full Mock Test (Bilingual + Math + Passage)", "BSSC CGL", 1800, 4.0, 1.0, 40.0, True),
            ("BPSC 71st Combined Prelims Practice Set (GS + Bihar GK + Math)", "BPSC Prelims", 1500, 1.0, 0.33, 8.0, False),
            ("BPSSC Bihar Police Daroga (SI) Full Practice Set", "BPSSC SI", 1500, 2.0, 0.2, 16.0, False),
            ("CSBC Bihar Police Constable CBT Mock Test", "CSBC Constable", 1200, 1.0, 0.0, 8.0, False),
            ("Banking PO/Clerk Reasoning & Seating Arrangement Special", "Banking", 1500, 1.0, 0.25, 8.0, False),
        ]

        created_tests = 0
        created_qs = 0
        first_test_id = 0

        for t_idx, (title, subj, dur_sec, pos_m, neg_m, pass_m, has_sections) in enumerate(test_defs):
            existing = conn.execute("SELECT id FROM mock_tests WHERE title = ?", (title,)).fetchone()
            if existing:
                if t_idx == 0:
                    first_test_id = int(existing[0])
                continue

            # Select question slice (25 for BSSC, 20 for others)
            if t_idx == 0:
                chosen = [q for q in pack if q["group"] in ("passage", "core")][:25]
            elif t_idx == 4:
                chosen = [q for q in pack if q["group"] in ("seating", "core")][:20]
            else:
                chosen = [q for q in pack if q["group"] in ("core", "passage")][:20]

            slug = f"seed-test-{t_idx+1}-{secrets.token_hex(3)}"
            cur = conn.execute(
                """
                INSERT INTO mock_tests (
                    tenant_id, slug, title, description, instructions, test_type, subject,
                    topics_json, default_lang, allow_guest, eligible_classes_json, eligible_batches_json,
                    total_questions, total_marks, duration_sec, max_attempts, passing_marks,
                    negative_marking_enabled, default_pos_marks, default_neg_marks,
                    randomize_questions, randomize_options, has_sections,
                    per_question_time_limit_sec, allow_pause, allow_resume,
                    result_visibility, explanation_visibility, auto_submit_on_timeout,
                    status, version, created_by_role, created_by_id, created_by_name,
                    created_at_utc, updated_at_utc
                ) VALUES (1,?,?,?,?,?,?,?,?,1,'[]','[]',?,?,?,0,?,?,?,?,0,0,?,0,1,1,'immediate','immediate',1,'published',1,'admin',1,'LoadSeeder',?,?)
                """,
                (
                    slug, title, f"Bilingual competitive CBT practice test for {subj}.",
                    "Read all questions carefully. Bilingual English & Hindi toggle available inside the runner.",
                    "full_length", subj, json.dumps([subj]), "en",
                    len(chosen), round(len(chosen) * pos_m, 2), dur_sec, pass_m,
                    1 if neg_m > 0 else 0, pos_m, neg_m, 1 if has_sections else 0,
                    now_iso, now_iso,
                ),
            )
            tid = int(cur.lastrowid)
            created_tests += 1
            if t_idx == 0:
                first_test_id = tid

            sec_ids: Dict[str, int] = {}
            if has_sections:
                for order_i, (sname, ssubj, sdur) in enumerate([
                    ("Comprehension Passage", "Comprehension", 360),
                    ("GK & Science", "GK", 720),
                    ("Math & Reasoning", "Mathematics", 720),
                ], start=1):
                    sc = conn.execute(
                        "INSERT INTO mock_test_sections (test_id, name, subject, section_order, duration_sec, pos_marks, neg_marks, question_count) VALUES (?,?,?,?,?,?,?,0)",
                        (tid, sname, ssubj, order_i, sdur, pos_m, neg_m),
                    )
                    sec_ids[sname] = int(sc.lastrowid)

            snap_questions = []
            for q_ord, q in enumerate(chosen, start=1):
                qc = conn.execute(
                    """
                    INSERT INTO mock_questions (
                        tenant_id, question_type, question_text_en, question_text_hi,
                        explanation_en, explanation_hi, subject, topic, chapter, difficulty,
                        pos_marks, neg_marks, image_url, table_en_json, table_hi_json,
                        passage_text, math_enabled, status, created_by_role, created_by_id,
                        created_at_utc, updated_at_utc
                    ) VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'admin',1,?,?)
                    """,
                    (
                        q["type"], q["en"], q["hi"], q["exp_en"], q["exp_hi"],
                        q["subj"], q["chapter"], q["chapter"], "medium", pos_m, neg_m,
                        q["img"], q["tbl_en"], q["tbl_hi"], q["passage"], q["math"],
                        "active", now_iso, now_iso,
                    ),
                )
                qid = int(qc.lastrowid)
                created_qs += 1
                opt_objs = []
                for oi, ((oen, ohi), key) in enumerate(zip(q["opts"], ("A", "B", "C", "D")), start=1):
                    is_c = 1 if key == q["ans"] else 0
                    conn.execute(
                        "INSERT INTO mock_question_options (question_id, option_key, option_text_en, option_text_hi, image_url, is_correct, display_order) VALUES (?,?,?,?,'',?,?)",
                        (qid, key, oen, ohi, is_c, oi),
                    )
                    opt_objs.append({"option_key": key, "option_text_en": oen, "option_text_hi": ohi, "image_url": "", "is_correct": is_c})

                sec_id = None
                if has_sections:
                    if q["group"] == "passage":
                        sec_id = sec_ids["Comprehension Passage"]
                    elif q["subj"] in ("Mathematics", "Reasoning"):
                        sec_id = sec_ids["Math & Reasoning"]
                    else:
                        sec_id = sec_ids["GK & Science"]

                conn.execute(
                    "INSERT INTO mock_test_questions (test_id, section_id, question_id, question_order) VALUES (?,?,?,?)",
                    (tid, sec_id, qid, q_ord),
                )
                snap_questions.append({
                    "id": qid, "section_id": sec_id, "question_type": q["type"],
                    "question_text_en": q["en"], "question_text_hi": q["hi"],
                    "explanation_en": q["exp_en"], "explanation_hi": q["exp_hi"],
                    "subject": q["subj"], "topic": q["chapter"], "chapter": q["chapter"],
                    "difficulty": "medium", "effective_pos_marks": pos_m, "effective_neg_marks": neg_m,
                    "image_url": q["img"], "table_en_json": q["tbl_en"], "table_hi_json": q["tbl_hi"],
                    "passage_text": q["passage"], "math_enabled": bool(q["math"]), "options": opt_objs,
                })

            if has_sections:
                conn.execute(
                    "UPDATE mock_test_sections SET question_count = (SELECT COUNT(*) FROM mock_test_questions mtq WHERE mtq.section_id = mock_test_sections.id) WHERE test_id = ?",
                    (tid,),
                )

            # Seed 3 realistic peer submitted attempts on Test #1 so Rank Predictor & Topper Comparison work immediately
            if t_idx == 0:
                sec_list = [{"id": sid, "name": sname, "duration_sec": 600} for sname, sid in sec_ids.items()]
                snapshot = {
                    "test_id": tid, "slug": slug, "title": title, "subject": subj, "version": 1,
                    "duration_sec": dur_sec, "passing_marks": pass_m, "negative_marking_enabled": 1,
                    "default_pos_marks": pos_m, "default_neg_marks": neg_m, "allow_pause": 1, "allow_resume": 1,
                    "result_visibility": "immediate", "explanation_visibility": "immediate",
                    "auto_submit_on_timeout": 1, "default_lang": "en", "sections": sec_list, "questions": snap_questions,
                }
                q_order = [q["id"] for q in snap_questions]
                opt_orders = {str(q["id"]): ["A", "B", "C", "D"] for q in snap_questions}
                peer_profiles = [
                    ("Aarav Topper", 9001, 20, 3, 2, 740),
                    ("Priya Candidate", 9002, 16, 6, 3, 980),
                    ("Vikash Learner", 9003, 12, 8, 5, 1120),
                ]
                for p_name, p_uid, p_corr, p_wrong, p_skip, p_time in peer_profiles:
                    a_uid = str(uuid.uuid4())
                    total_sc = round(p_corr * pos_m - p_wrong * neg_m, 2)
                    max_m = round(len(snap_questions) * pos_m, 2)
                    acc = round((p_corr / max(1, p_corr + p_wrong)) * 100.0, 2)
                    pct = round((total_sc / max_m) * 100.0, 2)
                    ac = conn.execute(
                        """
                        INSERT INTO mock_test_attempts (
                            attempt_uid, test_id, attempt_number, user_role, user_id, user_name,
                            candidate_name, candidate_admission_no, selected_lang, is_guest_access,
                            status, active_tab_token, is_practice_incorrect, test_snapshot_json,
                            question_order_json, option_orders_json, started_at_utc, last_resumed_at_utc,
                            submitted_at_utc, server_deadline_utc, elapsed_sec, created_at_utc, updated_at_utc
                        ) VALUES (?,?,1,'guest',?,?,?,?,'en',1,'submitted','',0,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            a_uid, tid, p_uid, p_name, p_name, "",
                            json.dumps(snapshot, ensure_ascii=False), json.dumps(q_order), json.dumps(opt_orders),
                            now_iso, now_iso, now_iso, now_iso, p_time, now_iso, now_iso,
                        ),
                    )
                    aid = int(ac.lastrowid)
                    for qi, qq in enumerate(snap_questions):
                        corr_k = next(o["option_key"] for o in qq["options"] if o["is_correct"] == 1)
                        if qi < p_corr:
                            sel, is_c, aw, st = [corr_k], 1, pos_m, "answered"
                        elif qi < p_corr + p_wrong:
                            wk = next(o["option_key"] for o in qq["options"] if o["option_key"] != corr_k)
                            sel, is_c, aw, st = [wk], 0, -neg_m, "answered"
                        else:
                            sel, is_c, aw, st = [], None, 0.0, "not_answered"
                        conn.execute(
                            "INSERT INTO mock_test_answers (attempt_id, question_id, selected_options_json, status, is_marked_for_review, is_visited, is_correct, marks_awarded, updated_at_utc) VALUES (?,?,?,?,0,1,?,?,?)",
                            (aid, qq["id"], json.dumps(sel), st, is_c, aw, now_iso),
                        )
                        conn.execute(
                            "INSERT INTO mock_test_question_visits (attempt_id, question_id, first_opened_at_utc, last_opened_at_utc, total_time_sec, visit_count, updated_at_utc) VALUES (?,?,?,?,?,1,?)",
                            (aid, qq["id"], now_iso, now_iso, max(8, p_time // len(snap_questions)), now_iso),
                        )
                    conn.execute(
                        """
                        INSERT INTO mock_test_results (
                            attempt_id, test_id, user_role, user_id, total_score, max_marks,
                            percentage, passed, correct_count, incorrect_count, unattempted_count,
                            accuracy_pct, positive_marks_total, negative_marks_total,
                            time_taken_sec, avg_time_per_question_sec,
                            subject_breakdown_json, topic_breakdown_json, difficulty_breakdown_json,
                            section_breakdown_json, computed_at_utc
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'{}','{}','{}','{}',?)
                        """,
                        (
                            aid, tid, "guest", p_uid, total_sc, max_m, pct, 1 if total_sc >= pass_m else 0,
                            p_corr, p_wrong, p_skip, acc, round(p_corr * pos_m, 2), round(p_wrong * neg_m, 2),
                            p_time, round(p_time / len(snap_questions), 1), now_iso,
                        ),
                    )

        conn.commit()
        return {
            "created_tests": created_tests,
            "created_questions": created_qs,
            "total_mock_tests": int(conn.execute("SELECT COUNT(*) FROM mock_tests WHERE status='published'").fetchone()[0]),
            "total_mock_questions": int(conn.execute("SELECT COUNT(*) FROM mock_questions").fetchone()[0]),
            "total_mock_attempts": int(conn.execute("SELECT COUNT(*) FROM mock_test_attempts").fetchone()[0]),
        }
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed load-test students, faculty, exams, and CBT mock tests.")
    parser.add_argument("--students", type=int, default=1050, help="Target total active students (default: 1050)")
    parser.add_argument("--teachers", type=int, default=55, help="Target total active teachers (default: 55)")
    args = parser.parse_args()

    t0 = datetime.now()
    m_res = seed_main_db(max(1, args.students), max(1, args.teachers))
    e_res = seed_exam_db()
    elapsed = (datetime.now() - t0).total_seconds()

    print("=== Load-Test Seeding Complete ===")
    print(f"Elapsed: {elapsed:.2f}s")
    print("Main DB:", json.dumps(m_res))
    print("Exam DB:", json.dumps(e_res))
    print("Demo Student Password: Student@2026 (usernames: s26001, s26002, ...)")
    print("Demo Faculty Password: Teacher@2026 (usernames: fac_001, fac_002, ...)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
