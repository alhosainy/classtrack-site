#!/usr/bin/env python3
"""Generate a full ClassTrack dummy dataset as a restorable backup.

Produces `classtrack_dummy.db` (SQLite, schema v14 — the current on-device
version) plus a `classtrack_backup_<date>.zip` wrapper. v14 is written
directly (uuid v4 text ids, structural `students.group_id`, the
`schedule_rows` child table, integer `*_cents` money) so a restore via
`DataBackupService.restoreBackup` copies the store as-is and the SQLCipher
re-key path encrypts it on first open — no legacy conversion, no lost
schedule rows.

Every row seeds `dirty = 0` (the demo looks pristine and nothing syncs by
itself; only edits made in the UI go dirty). `user_id` is the offline
sentinel, so the dataset is portable and adoption/or login decides the owner.

The `.zip` ships WITHOUT a `preferences.json` entry: restoring it keeps the
current login and settings. Restoring the plain `.db` does the same.

Usage:  python generate_dummy_backup.py
Output: ./classtrack_dummy.db
        ./classtrack_backup_<yyyy-MM-dd>.zip
"""

import json
import sqlite3
import uuid
import zipfile
from datetime import date, datetime, timezone

OWNER = "offline-user"  # offline sentinel; every row stays local-only
TS = "2026-09-17T22:00:00.000Z"  # fixed updated_at; dirty=0 rows never sync

# v14 schema — mirrors DatabaseHelper._onCreate in the app (v14).
DDL = """
CREATE TABLE students (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  parent_phone TEXT,
  qr_token TEXT UNIQUE,
  group_id TEXT NOT NULL,
  notes TEXT,
  is_archived INTEGER NOT NULL DEFAULT 0,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  FOREIGN KEY (group_id) REFERENCES groups (id)
);
CREATE TABLE groups (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  subject TEXT,
  fee_per_student REAL DEFAULT 0,
  fee_per_student_cents INTEGER NOT NULL DEFAULT 0,
  type TEXT DEFAULT 'center',
  sort_order INTEGER DEFAULT 0,
  billing_mode TEXT NOT NULL DEFAULT 'monthly',
  fee_per_session REAL NOT NULL DEFAULT 0,
  fee_per_session_cents INTEGER NOT NULL DEFAULT 0,
  whatsapp_group TEXT NOT NULL DEFAULT '',
  is_archived INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE schedule_rows (
  id TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  weekday INTEGER NOT NULL,
  start_time TEXT NOT NULL,
  end_time TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  UNIQUE (group_id, weekday, start_time),
  FOREIGN KEY (group_id) REFERENCES groups (id)
);
CREATE INDEX IF NOT EXISTS ix_schedule_rows_group ON schedule_rows (group_id);
CREATE TABLE attendance (
  id TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  student_id TEXT NOT NULL,
  date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'absent',
  homework TEXT NOT NULL DEFAULT 'not_done',
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  UNIQUE (student_id, date, group_id),
  FOREIGN KEY (group_id) REFERENCES groups (id),
  FOREIGN KEY (student_id) REFERENCES students (id)
);
CREATE INDEX IF NOT EXISTS ix_attendance_group_date ON attendance (group_id, date);
CREATE TABLE test_definitions (
  id TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  name TEXT NOT NULL,
  date TEXT,
  max_score INTEGER NOT NULL DEFAULT 20,
  sort_order INTEGER NOT NULL DEFAULT 0,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  FOREIGN KEY (group_id) REFERENCES groups (id)
);
CREATE INDEX IF NOT EXISTS ix_test_definitions_group ON test_definitions (group_id);
CREATE TABLE tests (
  id TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  student_id TEXT NOT NULL,
  test_definition_id TEXT NOT NULL,
  score INTEGER NOT NULL DEFAULT 0,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  UNIQUE (student_id, test_definition_id),
  FOREIGN KEY (group_id) REFERENCES groups (id),
  FOREIGN KEY (student_id) REFERENCES students (id),
  FOREIGN KEY (test_definition_id) REFERENCES test_definitions (id) ON DELETE CASCADE
);
CREATE TABLE payments (
  id TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  student_id TEXT NOT NULL,
  month TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'unpaid',
  amount REAL NOT NULL DEFAULT 0,
  amount_cents INTEGER NOT NULL DEFAULT 0,
  date TEXT,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  UNIQUE (student_id, month, group_id),
  FOREIGN KEY (group_id) REFERENCES groups (id),
  FOREIGN KEY (student_id) REFERENCES students (id)
);
CREATE TABLE session_payments (
  group_id TEXT NOT NULL,
  student_id TEXT NOT NULL,
  session_date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'unpaid',
  amount REAL NOT NULL DEFAULT 0,
  amount_cents INTEGER NOT NULL DEFAULT 0,
  date TEXT,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (student_id, group_id, session_date),
  FOREIGN KEY (group_id) REFERENCES groups (id),
  FOREIGN KEY (student_id) REFERENCES students (id)
);
CREATE TABLE group_report_templates (
  group_id TEXT PRIMARY KEY,
  daily_title TEXT NOT NULL DEFAULT '',
  daily_greeting TEXT NOT NULL DEFAULT '',
  daily_intro TEXT NOT NULL DEFAULT '',
  daily_message TEXT NOT NULL DEFAULT '',
  daily_sign_off TEXT NOT NULL DEFAULT '',
  grades_title TEXT NOT NULL DEFAULT '',
  grades_greeting TEXT NOT NULL DEFAULT '',
  grades_intro TEXT NOT NULL DEFAULT '',
  grades_message TEXT NOT NULL DEFAULT '',
  grades_sign_off TEXT NOT NULL DEFAULT '',
  FOREIGN KEY (group_id) REFERENCES groups (id) ON DELETE CASCADE
);
CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  group_id TEXT NOT NULL,
  date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'scheduled',
  moved_to_date TEXT,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1,
  UNIQUE (group_id, date),
  FOREIGN KEY (group_id) REFERENCES groups (id)
);
CREATE TABLE profiles (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL DEFAULT '',
  subjects TEXT NOT NULL DEFAULT '[]',
  photo_url TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'teacher',
  updated_at TEXT NOT NULL DEFAULT '',
  deleted_at TEXT,
  dirty INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE sync_tombstones (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  table_name TEXT NOT NULL,
  row_key_json TEXT NOT NULL,
  user_id TEXT NOT NULL DEFAULT 'offline-user',
  deleted_at TEXT NOT NULL DEFAULT '',
  dirty INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS ix_students_group ON students (group_id);
CREATE INDEX IF NOT EXISTS ix_sync_tombstones_pending
  ON sync_tombstones (table_name, user_id, dirty);
"""


def uid() -> str:
    return str(uuid.uuid4())


def stamp() -> dict:
    return {
        "user_id": OWNER,
        "updated_at": TS,
        "deleted_at": None,
        "dirty": 0,
    }


# Sept 2026 dates. Weekday per Dart: Mon=1 .. Sun=7.
SEP_SUN = ["2026-09-06", "2026-09-13", "2026-09-20", "2026-09-27"]
SEP_MON = ["2026-09-07", "2026-09-14", "2026-09-21", "2026-09-28"]
SEP_TUE = ["2026-09-01", "2026-09-08", "2026-09-15", "2026-09-22", "2026-09-29"]
SEP_WED = ["2026-09-02", "2026-09-09", "2026-09-16", "2026-09-23", "2026-09-30"]
SEP_THU = ["2026-09-03", "2026-09-10", "2026-09-17", "2026-09-24"]
SEP_FRI = ["2026-09-04", "2026-09-11", "2026-09-18", "2026-09-25"]
SEP_SAT = ["2026-09-05", "2026-09-12", "2026-09-19", "2026-09-26"]


def main() -> None:
    import glob
    import os
    for stale in glob.glob("classtrack_dummy.db") + \
            glob.glob("classtrack_backup_*.zip"):
        os.remove(stale)

    conn = sqlite3.connect("classtrack_dummy.db")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.executescript(DDL)
    conn.execute("PRAGMA user_version = 14;")
    cur = conn.cursor()

    # ---------------- Groups (5, all الرياضيات; one online per-session) ----
    # name, type, billing, monthly_cents, session_cents, sort
    group_specs = [
        ("الصف الأول الإعدادي", "center", "monthly", 30000, 0, 0),
        ("الصف الثاني الإعدادي", "center", "monthly", 35000, 0, 1),
        ("الصف الثالث الإعدادي", "center", "monthly", 40000, 0, 2),
        ("الصف الأول الثانوي", "center", "monthly", 50000, 0, 3),
        ("أولى ثانوي - أونلاين", "online", "per_session", 0, 12000, 4),
    ]
    groups = []
    for i, (name, gtype, billing, cents_m, cents_s, order) in enumerate(group_specs):
        gid = uid()
        groups.append((gid, name))
        cur.execute(
            """INSERT INTO groups (id, name, user_id, subject, fee_per_student,
               fee_per_student_cents, type, sort_order, billing_mode,
               fee_per_session, fee_per_session_cents, whatsapp_group,
               is_archived, updated_at, deleted_at, dirty)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (gid, name, OWNER, "الرياضيات",
             cents_m / 100 if cents_m else 0, cents_m,
             gtype, order, billing,
             cents_s / 100 if cents_s else 0, cents_s,
             f"{name} - واتساب", 0,
             TS, None, 0),
        )

    # ---------------- Schedule rows ----------------
    # (group_index, weekday, start, end, sort)  — weekday Mon=1..Sun=7
    schedules = [
        (0, 7, "17:00", "19:00", 0), (0, 2, "17:00", "19:00", 1),
        (0, 4, "17:00", "19:00", 2),
        (1, 7, "19:00", "21:00", 0), (1, 3, "19:00", "21:00", 1),
        (2, 6, "16:00", "19:00", 0), (2, 3, "16:00", "19:00", 1),
        (3, 1, "18:00", "20:00", 0), (3, 4, "18:00", "20:00", 1),
        # Online group holds Friday + Monday — Friday keeps today's flow alive.
        (4, 5, "10:00", "12:00", 0), (4, 1, "10:00", "12:00", 1),
    ]
    for gi, wd, st, et, sort in schedules:
        gid = groups[gi][0]
        cur.execute(
            """INSERT INTO schedule_rows (id, group_id, weekday, start_time,
               end_time, sort_order, user_id, updated_at, deleted_at, dirty)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (uid(), gid, wd, st, et, sort, OWNER, TS, None, 0),
        )

    # ---------------- Students (30 across 5 groups) ----------------
    # name lists per group index
    student_names = [
        ["عمر خالد", "علي حسن", "مريم إبراهيم", "يوسف سامي", "جنى أحمد",
         "فارس محمد", "ليلى عمرو"],
        ["كريم عادل", "نور وليد", "حبيبة مصطفى", "آدم شريف", "ريم طارق",
         "سلمى ياسر"],
        ["ملك سعيد", "حمزة نبيل", "أية شوقي", "بلال عثمان", "دانة خيري",
         "عمران فتحي"],
        ["ياسمين ربيع", "طه عمار", "مها جلال", "لؤي عصام", "سارة فؤاد",
         "زياد رمضان"],
        ["ندى حازم", "إياد سمير", "شهد منير", "معاذ أشرف", "رنا وحيد"],
    ]
    students = {}  # gi -> [sid]
    phone = 4501
    for gi, names in enumerate(student_names):
        gid = groups[gi][0]
        students[gi] = []
        for name in names:
            sid = uid()
            students[gi].append(sid)
            cur.execute(
                """INSERT INTO students (id, name, parent_phone, qr_token,
                   group_id, notes, is_archived, user_id, updated_at,
                   deleted_at, dirty) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (sid, name, f"0100 123 {phone}", uid(), gid, "",
                 0, OWNER, TS, None, 0),
            )
            phone += 1

    # ---------------- Attendance (Sept 1–23; today the 24th stays open) -----
    # (group_index, [session dates]) — g3's Wed 2026-09-16 is cancelled below.
    att_dates = [
        (0, ["2026-09-06", "2026-09-08", "2026-09-10", "2026-09-13",
             "2026-09-15", "2026-09-17", "2026-09-20", "2026-09-22"]),
        (1, ["2026-09-06", "2026-09-09", "2026-09-13", "2026-09-16",
             "2026-09-20", "2026-09-23"]),
        (2, ["2026-09-05", "2026-09-09", "2026-09-12", "2026-09-19",
             "2026-09-23"]),
        (3, ["2026-09-07", "2026-09-10", "2026-09-14", "2026-09-17",
             "2026-09-21"]),
        (4, ["2026-09-07", "2026-09-11", "2026-09-14", "2026-09-18",
             "2026-09-21"]),
    ]
    hw_by_status = {"present": "complete", "late": "incomplete",
                    "absent": "weak"}
    # deterministic status pattern per student index (rotate) for realism
    acc = 0
    for gi, dates in att_dates:
        roster = students[gi]
        for d in dates:
            for k, sid in enumerate(roster):
                roll = (acc + k) % 20
                if roll < 16:
                    status = "present"
                elif roll < 18:
                    status = "late"
                else:
                    status = "absent"
                cur.execute(
                    """INSERT INTO attendance (id, group_id, student_id, date,
                       status, homework, user_id, updated_at, deleted_at, dirty)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (uid(), groups[gi][0], sid, d, status, hw_by_status[status],
                     OWNER, TS, None, 0),
                )
                acc += 1

    # ---------------- Cancelled session (g3 Wed 2026-09-16) ------------------
    cur.execute(
        """INSERT INTO sessions (id, group_id, date, status, moved_to_date,
           user_id, updated_at, deleted_at, dirty) VALUES (?,?,?,?,?,?,?,?,?)""",
        (uid(), groups[2][0], "2026-09-16", "cancelled", None,
         OWNER, TS, None, 0),
    )

    # ---------------- Tests (one definition per group) -----------------------
    test_meta = [
        (0, "اختبار شهر سبتمبر", "2026-09-12", 20),
        (1, "اختبار شهر سبتمبر", "2026-09-13", 20),
        (2, "اختبار شهر سبتمبر", "2026-09-12", 20),
        (3, "اختبار شهر سبتمبر", "2026-09-14", 20),
        (4, "اختبار شهر سبتمبر", "2026-09-13", 20),
    ]
    for gi, name, d, mx in test_meta:
        gid = groups[gi][0]
        td_id = uid()
        cur.execute(
            """INSERT INTO test_definitions (id, group_id, name, date,
               max_score, sort_order, user_id, updated_at, deleted_at, dirty)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (td_id, gid, name, d, mx, 0, OWNER, TS, None, 0),
        )
        # plausible scores: high school group a little harder than prep
        base = 14 if gi >= 3 else 16
        for sid in students[gi]:
            score = base + (int(sid[-2:], 16) % 5) - 2
            score = max(9, min(mx, score))
            cur.execute(
                """INSERT INTO tests (id, group_id, student_id,
                   test_definition_id, score, user_id, updated_at, deleted_at,
                   dirty) VALUES (?,?,?,?,?,?,?,?,?)""",
                (uid(), gid, sid, td_id, score, OWNER, TS, None, 0),
            )
            acc += 1

    # ---------------- Payments (monthly groups) -----------------------------
    # statuses cycled deterministically per student for variety
    for gi in range(4):
        gid = groups[gi][0]
        # per-group fee; step over gi -> cents
        cents = group_specs[gi][3]
        for k, sid in enumerate(students[gi]):
            roll = (acc + k) % 10
            if roll < 6:
                status, paid_cents, day = "paid", cents, f"2026-09-{2 + k % 9:02d}"
            elif roll < 8:
                status, paid_cents, day = "partial", cents // 2, "2026-09-10"
            else:
                status, paid_cents, day = "unpaid", 0, None
            cur.execute(
                """INSERT INTO payments (id, group_id, student_id, month,
                   status, amount, amount_cents, date, user_id, updated_at,
                   deleted_at, dirty) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (uid(), gid, sid, "2026-09", status,
                 paid_cents / 100, paid_cents, day, OWNER, TS, None, 0),
            )
            acc += 1
        # August history: g1 + g4 fully paid last month
        if gi in (0, 3):
            for sid in students[gi]:
                cur.execute(
                    """INSERT INTO payments (id, group_id, student_id, month,
                       status, amount, amount_cents, date, user_id, updated_at,
                       deleted_at, dirty) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (uid(), gid, sid, "2026-08", "paid",
                     cents / 100, cents, "2026-08-05", OWNER, TS, None, 0),
                )

    # ---------------- Session payments (online per-session group) ------------
    # paid per held session before today: Mon 7, Fri 11, Mon 14, Fri 18, Mon 21
    online_gid = groups[4][0]
    for d in ["2026-09-07", "2026-09-11", "2026-09-14", "2026-09-18",
              "2026-09-21"]:
        for k, sid in enumerate(students[4]):
            roll = (acc + k) % 10
            if roll < 7:
                status, paid_cents, day = "paid", 12000, d
            elif roll < 9:
                status, paid_cents, day = "partial", 6000, d
            else:
                status, paid_cents, day = "unpaid", 0, None
            cur.execute(
                """INSERT INTO session_payments (group_id, student_id,
                   session_date, status, amount, amount_cents, date, user_id,
                   updated_at, deleted_at, dirty)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (online_gid, sid, d, status, paid_cents / 100, paid_cents, day,
                 OWNER, TS, None, 0),
            )
            acc += 1

    # ---------------- Teacher profile ---------------------------------------
    cur.execute(
        """INSERT INTO profiles (id, name, subjects, photo_url, role,
           updated_at, deleted_at, dirty) VALUES (?,?,?,?,?,?,?,?)""",
        (OWNER, "أ. أحمد حسن",
         json.dumps(["الرياضيات"], ensure_ascii=False),
         "", "teacher", TS, None, 0),
    )

    conn.commit()
    conn.close()

    stamp_date = date.today().isoformat()
    zip_path = f"classtrack_backup_{stamp_date}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write("classtrack_dummy.db", f"classtrack_backup_{stamp_date}.db")
        # NOTE: no preferences.json — restore keeps login and settings.

    # Quick sanity report
    def count(tbl: str) -> int:
        c = sqlite3.connect("classtrack_dummy.db")
        n = c.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
        c.close()
        return n

    print(f"Wrote {zip_path}")
    for tbl in ("groups", "students", "schedule_rows", "attendance",
                "sessions", "test_definitions", "tests", "payments",
                "session_payments", "profiles"):
        print(f"  {tbl}: {count(tbl)}")


if __name__ == "__main__":
    main()