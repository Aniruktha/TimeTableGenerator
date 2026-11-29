"""The site's own records: accounts, sign-in sessions, published timetables.

One SQLite file (``<state_dir>/ttgen.db``).  It is the only thing that needs
backing up -- ``tt backup`` copies it safely while the site is up.  Stdlib
only, no ORM: ``SCHEMA`` is the original layout and ``MIGRATIONS`` the
numbered steps since, applied once each on start-up.

Passwords are stored as scrypt hashes.  Session tokens are random and only
their SHA-256 is stored, so a leaked database copy cannot be used to sign in.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterator

import yaml

from . import settings

ROLES = ("admin", "teacher", "student")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY,
    username    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name        TEXT NOT NULL,
    role        TEXT NOT NULL CHECK (role IN ('admin', 'teacher', 'student')),
    password    TEXT NOT NULL,
    staff_id    TEXT,               -- teacher: the staff id in the timetable data
    group_id    TEXT,               -- student: the class id in the timetable data
    must_change INTEGER NOT NULL DEFAULT 1,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  INTEGER NOT NULL,
    last_login  INTEGER
);
CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,   -- sha256 of the cookie value
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS publications (
    id           INTEGER PRIMARY KEY,
    title        TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    published_at INTEGER NOT NULL,
    published_by TEXT NOT NULL,
    current      INTEGER NOT NULL DEFAULT 0,   -- live for its department
    department   TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
    payload      TEXT NOT NULL,     -- JSON: grid, classes, staff, rooms, meetings
    setup        TEXT,              -- JSON: the builder setup it came from
    csv          TEXT NOT NULL,
    html         TEXT NOT NULL
);
"""

_ready: set[str] = set()


def db_path() -> Path:
    return settings.get().state_dir / "ttgen.db"


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        if str(path) not in _ready:
            con.execute("PRAGMA journal_mode = WAL")
            con.executescript(SCHEMA)
            _migrate(con)
            _ready.add(str(path))
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def _columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}


def _m1_department(con: sqlite3.Connection) -> None:
    # 1.0 had one live timetable for everyone; it becomes the timetable of an
    # unnamed department and stays live.
    if "department" not in _columns(con, "publications"):
        con.execute("ALTER TABLE publications ADD COLUMN department "
                    "TEXT NOT NULL DEFAULT '' COLLATE NOCASE")


def _m2_one_live_per_department(con: sqlite3.Connection) -> None:
    # The database itself now refuses two live versions for one department.
    # Should an old database somehow have two, the newest stays live.
    con.execute("UPDATE publications SET current = 0 WHERE current = 1 AND id NOT IN "
                "(SELECT MAX(id) FROM publications WHERE current = 1 GROUP BY department)")
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_live_per_department "
                "ON publications(department) WHERE current = 1")


def _m3_drafts(con: sqlite3.Connection) -> None:
    # Generated but not yet published timetables, so a restart (or a busy day
    # in another department) no longer loses them.
    con.executescript("""
        CREATE TABLE IF NOT EXISTS drafts (
            id          TEXT PRIMARY KEY,
            department  TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
            created_by  INTEGER REFERENCES users(id) ON DELETE SET NULL,
            created_at  INTEGER NOT NULL,
            setup       TEXT NOT NULL,     -- JSON: the setup exactly as it was solved
            meetings    TEXT NOT NULL,     -- JSON: the solution's meetings
            locked      TEXT NOT NULL      -- JSON: [group, course, day, period] kept in place
        );
        CREATE INDEX IF NOT EXISTS drafts_created ON drafts(created_at);
    """)


def _saved_folder() -> Path:
    env = os.environ.get("TTGEN_SAVED_DIR")
    return Path(env) if env else settings.home() / "saved"


def _m4_departments(con: sqlite3.Connection) -> None:
    """Departments, department administrators, and setups kept per department.

    An administrator with no department is a *college* administrator (every
    department, plus departments, people and college-wide holds); one with a
    department works on that department only.  Teachers and students carry
    the department that manages their account.
    """
    con.executescript("""
        CREATE TABLE IF NOT EXISTS departments (
            code        TEXT PRIMARY KEY COLLATE NOCASE,   -- short name used everywhere
            name        TEXT NOT NULL,                      -- full name for people
            active      INTEGER NOT NULL DEFAULT 1,
            created_at  INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS setups (
            id          INTEGER PRIMARY KEY,
            department  TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
            title       TEXT NOT NULL COLLATE NOCASE,
            setup       TEXT NOT NULL,                      -- JSON, as the builder sends it
            updated_by  TEXT NOT NULL DEFAULT '',
            updated_at  INTEGER NOT NULL,
            version     INTEGER NOT NULL DEFAULT 1,
            UNIQUE (department, title)
        );
        CREATE TABLE IF NOT EXISTS college_holds (
            id          INTEGER PRIMARY KEY,
            day         TEXT NOT NULL,                      -- MON, TUE, ...
            start       TEXT NOT NULL,                      -- HH:MM
            end         TEXT NOT NULL,
            label       TEXT NOT NULL DEFAULT ''
        );
    """)
    if "department" not in _columns(con, "users"):
        con.execute("ALTER TABLE users ADD COLUMN department TEXT COLLATE NOCASE")
    t = now()
    for (dept,) in con.execute("SELECT DISTINCT department FROM publications "
                               "WHERE department != ''").fetchall():
        con.execute("INSERT OR IGNORE INTO departments (code, name, created_at) "
                    "VALUES (?, ?, ?)", (dept, dept, t))
    # Setups saved as files by earlier versions move into the database; the
    # files are left where they are, untouched.
    folder = _saved_folder()
    if folder.is_dir():
        for path in sorted(folder.glob("*.yaml")):
            try:
                raw = yaml.safe_load(path.read_text(encoding="utf-8"))
            except (OSError, yaml.YAMLError):
                continue
            if not isinstance(raw, dict):
                continue
            dept = " ".join(str(raw.get("department") or "").split())[:60]
            title = str(raw.get("name") or path.stem).strip()[:120] or path.stem
            con.execute(
                "INSERT OR IGNORE INTO setups (department, title, setup, updated_by,"
                " updated_at) VALUES (?, ?, ?, ?, ?)",
                (dept, title, json.dumps(raw), "imported", int(path.stat().st_mtime)))
            if dept:
                con.execute("INSERT OR IGNORE INTO departments (code, name, created_at) "
                            "VALUES (?, ?, ?)", (dept, dept, t))


def _m5_college_lists(con: sqlite3.Connection) -> None:
    # The college's own list of teachers and rooms.  Departments pick from it,
    # so a teacher or room shared between departments has one id everywhere --
    # which is what lets their timetables keep clear of each other.
    con.executescript("""
        CREATE TABLE IF NOT EXISTS college_staff (
            id          TEXT PRIMARY KEY COLLATE NOCASE,
            name        TEXT NOT NULL,
            kind        TEXT NOT NULL DEFAULT 'internal',
            department  TEXT NOT NULL DEFAULT '' COLLATE NOCASE,   -- home department
            active      INTEGER NOT NULL DEFAULT 1,
            updated_at  INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS college_rooms (
            id          TEXT PRIMARY KEY COLLATE NOCASE,
            kind        TEXT NOT NULL DEFAULT 'classroom',
            capacity    INTEGER NOT NULL DEFAULT 40,
            building    TEXT NOT NULL DEFAULT '',
            facilities  TEXT NOT NULL DEFAULT '[]',               -- JSON list
            active      INTEGER NOT NULL DEFAULT 1,
            updated_at  INTEGER NOT NULL
        );
    """)


def _m6_audit(con: sqlite3.Connection) -> None:
    # Who did what, when: every change an administrator makes, and failed sign-ins.
    con.executescript("""
        CREATE TABLE IF NOT EXISTS audit (
            id          INTEGER PRIMARY KEY,
            at          INTEGER NOT NULL,
            user_id     INTEGER,
            username    TEXT NOT NULL DEFAULT '',
            department  TEXT NOT NULL DEFAULT '' COLLATE NOCASE,
            action      TEXT NOT NULL,
            target      TEXT NOT NULL DEFAULT '',
            detail      TEXT NOT NULL DEFAULT '{}'
        );
        CREATE INDEX IF NOT EXISTS audit_at ON audit(at);
        CREATE INDEX IF NOT EXISTS audit_department ON audit(department, at);
    """)


def _m7_student_choices(con: sqlite3.Connection) -> None:
    # A student's lab batch and elective subjects, so they see only their own
    # periods rather than every batch and elective of their class.
    cols = _columns(con, "users")
    if "batch" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN batch INTEGER")
    if "electives" not in cols:
        con.execute("ALTER TABLE users ADD COLUMN electives TEXT")  # JSON list of codes


# Applied in order, each exactly once; PRAGMA user_version counts how many a
# database has had.  Append new steps -- never edit or reorder old ones.  Each
# step must also be safe on a database created by the current SCHEMA.
MIGRATIONS = [_m1_department, _m2_one_live_per_department, _m3_drafts, _m4_departments,
              _m5_college_lists, _m6_audit, _m7_student_choices]


def _migrate(con: sqlite3.Connection) -> None:
    """Bring a database made by an older version up to date, in place."""
    done = con.execute("PRAGMA user_version").fetchone()[0]
    for i, step in enumerate(MIGRATIONS[done:], start=done + 1):
        step(con)
        con.execute(f"PRAGMA user_version = {i}")


def backup(dest_dir: Path | None = None, keep: int = 14) -> Path:
    """Copy the database, consistently, while the site keeps running.

    Uses SQLite's online backup, so a copy taken mid-publish is still a whole
    database.  Keeps the newest `keep` copies in `dest_dir` and removes older ones.
    """
    src = db_path()
    if not src.exists():
        raise StoreError(f"there is no database at {src} yet")
    dest_dir = dest_dir or (src.parent / "backups")
    dest_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    n = 1
    while (dest := dest_dir / f"ttgen-{stamp}-{n:02d}.db").exists():
        n += 1
    with connect() as con:          # also brings an old database up to date first
        out = sqlite3.connect(dest)
        try:
            con.backup(out)
        finally:
            out.close()
    if keep > 0:
        for old in sorted(dest_dir.glob("ttgen-*.db"))[:-keep]:
            old.unlink()
    return dest


def schema_version() -> int:
    with connect() as con:
        return con.execute("PRAGMA user_version").fetchone()[0]


def now() -> int:
    return int(time.time())


# --------------------------------------------------------------------------- #
# Passwords
# --------------------------------------------------------------------------- #

_N, _R, _P = 2**14, 8, 1
MIN_PASSWORD = 8


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(digest)}"


def check_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        got = hashlib.scrypt(
            password.encode(), salt=base64.b64decode(salt),
            n=int(n), r=int(r), p=int(p), dklen=32,
        )
        return hmac.compare_digest(got, base64.b64decode(digest))
    except (ValueError, TypeError):
        return False


# Checked against when the username does not exist, so a wrong username takes
# as long as a wrong password and the timing does not reveal who has an account.
_DUMMY = hash_password(secrets.token_hex(8))


def password_problem(password: str) -> str | None:
    if len(password) < MIN_PASSWORD:
        return f"use at least {MIN_PASSWORD} characters"
    if len(password) > 256:
        return "that password is too long"
    if password.isdigit() or password.lower() == password.lower()[0] * len(password):
        return "pick something harder to guess than that"
    return None


_TEMP_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"   # no 0/o, 1/l/i


def temp_password() -> str:
    """Easy to read aloud or copy off a printed slip: ``k7mq-x4tp-9wde``."""
    chars = "".join(secrets.choice(_TEMP_ALPHABET) for _ in range(12))
    return "-".join(chars[i:i + 4] for i in range(0, 12, 4))


# --------------------------------------------------------------------------- #
# Users
# --------------------------------------------------------------------------- #


@dataclass
class User:
    id: int
    username: str
    name: str
    role: str
    staff_id: str | None
    group_id: str | None
    must_change: bool
    active: bool
    created_at: int
    last_login: int | None
    department: str | None = None
    batch: int | None = None              # student: their lab batch (1, 2, ...)
    electives: list[str] | None = None    # student: the elective subject codes they take

    @property
    def is_college_admin(self) -> bool:
        """An administrator for every department (no department of their own)."""
        return self.role == "admin" and not self.department

    def public(self) -> dict[str, Any]:
        return asdict(self) | {"college_admin": self.is_college_admin}


def _user(row: sqlite3.Row | None) -> User | None:
    if row is None:
        return None
    return User(
        id=row["id"], username=row["username"], name=row["name"], role=row["role"],
        staff_id=row["staff_id"], group_id=row["group_id"],
        must_change=bool(row["must_change"]), active=bool(row["active"]),
        created_at=row["created_at"], last_login=row["last_login"],
        department=row["department"] or None,
        batch=row["batch"],
        electives=json.loads(row["electives"]) if row["electives"] else None,
    )


class StoreError(ValueError):
    """A request the store refuses, worded for the person who made it."""


def count_users() -> int:
    with connect() as con:
        return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def create_user(
    username: str, name: str, role: str, password: str, *,
    staff_id: str | None = None, group_id: str | None = None,
    must_change: bool = True, only_if_empty: bool = False, hashed: str | None = None,
    department: str | None = None, batch: int | None = None,
    electives: list[str] | None = None,
) -> User:
    if role not in ROLES:
        raise StoreError(f"unknown role {role!r}")
    with connect() as con:
        if only_if_empty and con.execute("SELECT COUNT(*) FROM users").fetchone()[0]:
            raise StoreError("the site is already set up -- sign in instead")
        try:
            cur = con.execute(
                "INSERT INTO users (username, name, role, password, staff_id, group_id,"
                " must_change, created_at, department, batch, electives)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (username, name, role, hashed or hash_password(password), staff_id or None,
                 group_id or None, int(must_change), now(), department or None, batch,
                 json.dumps(electives) if electives else None),
            )
        except sqlite3.IntegrityError as exc:
            raise StoreError(f"the username {username!r} is already taken") from exc
        return _user(con.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone())


def get_user(user_id: int) -> User | None:
    with connect() as con:
        return _user(con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def find_user(username: str) -> User | None:
    with connect() as con:
        return _user(
            con.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        )


def authenticate(username: str, password: str) -> User | None:
    with connect() as con:
        row = con.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if row is None:
        check_password(password, _DUMMY)
        return None
    if not check_password(password, row["password"]):
        return None
    return _user(row)


def list_users(department: str | None = None) -> list[User]:
    """Every account, or (with `department`) the accounts that department manages."""
    with connect() as con:
        if department is None:
            rows = con.execute("SELECT * FROM users ORDER BY role, name COLLATE NOCASE")
        else:
            rows = con.execute("SELECT * FROM users WHERE department = ? "
                               "ORDER BY role, name COLLATE NOCASE", (department,))
        return [_user(r) for r in rows.fetchall()]


def _admins_left(con: sqlite3.Connection, excluding: int) -> int:
    """College administrators other than `excluding` -- there must always be one."""
    return con.execute(
        "SELECT COUNT(*) FROM users WHERE role = 'admin' AND active = 1 AND id != ?"
        " AND (department IS NULL OR department = '')",
        (excluding,),
    ).fetchone()[0]


def _is_college_admin_row(row: sqlite3.Row) -> bool:
    return row["role"] == "admin" and not row["department"]


_EDITABLE = {"name", "role", "staff_id", "group_id", "active", "must_change", "department",
             "batch", "electives"}


def update_user(user_id: int, **fields: Any) -> User:
    fields = {k: v for k, v in fields.items() if k in _EDITABLE}
    with connect() as con:
        row = con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise StoreError("that account no longer exists")
        losing_admin = _is_college_admin_row(row) and (
            fields.get("role", "admin") != "admin" or fields.get("active", True) is False
            or bool(fields.get("department"))
        )
        if losing_admin and not _admins_left(con, user_id):
            raise StoreError("this is the only college administrator -- add another one first")
        if "department" in fields:
            fields["department"] = fields["department"] or None
        if "electives" in fields:
            fields["electives"] = json.dumps(fields["electives"]) if fields["electives"] else None
        if "batch" in fields:
            fields["batch"] = fields["batch"] or None
        if "role" in fields and fields["role"] not in ROLES:
            raise StoreError(f"unknown role {fields['role']!r}")
        for k in ("active", "must_change"):
            if k in fields:
                fields[k] = int(bool(fields[k]))
        if fields:
            cols = ", ".join(f"{k} = ?" for k in fields)
            con.execute(f"UPDATE users SET {cols} WHERE id = ?", (*fields.values(), user_id))
        if fields.get("active") == 0:
            con.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return _user(con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone())


def set_password(user_id: int, password: str, *, must_change: bool,
                 keep_session: str | None = None) -> None:
    """Change a password and sign the account out everywhere else."""
    with connect() as con:
        con.execute(
            "UPDATE users SET password = ?, must_change = ? WHERE id = ?",
            (hash_password(password), int(must_change), user_id),
        )
        keep = _digest(keep_session) if keep_session else ""
        con.execute("DELETE FROM sessions WHERE user_id = ? AND token != ?", (user_id, keep))


def delete_user(user_id: int) -> None:
    with connect() as con:
        row = con.execute("SELECT role, active, department FROM users WHERE id = ?",
                          (user_id,)).fetchone()
        if row is None:
            raise StoreError("that account no longer exists")
        if _is_college_admin_row(row) and not _admins_left(con, user_id):
            raise StoreError("this is the only college administrator -- add another one first")
        con.execute("DELETE FROM users WHERE id = ?", (user_id,))


# --------------------------------------------------------------------------- #
# Sessions
# --------------------------------------------------------------------------- #


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_session(user_id: int, hours: float) -> str:
    token = secrets.token_urlsafe(32)
    t = now()
    with connect() as con:
        con.execute("DELETE FROM sessions WHERE expires_at < ?", (t,))
        con.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (_digest(token), user_id, t, t + int(hours * 3600)),
        )
        con.execute("UPDATE users SET last_login = ? WHERE id = ?", (t, user_id))
    return token


def session_user(token: str | None) -> User | None:
    if not token:
        return None
    with connect() as con:
        row = con.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token = ? AND s.expires_at > ? AND u.active = 1",
            (_digest(token), now()),
        ).fetchone()
    return _user(row)


def end_session(token: str | None) -> None:
    if token:
        with connect() as con:
            con.execute("DELETE FROM sessions WHERE token = ?", (_digest(token),))


# --------------------------------------------------------------------------- #
# Published timetables
# --------------------------------------------------------------------------- #

_META = "id, title, note, published_at, published_by, current, department"


def _meta(row: sqlite3.Row) -> dict[str, Any]:
    return {k: row[k] for k in ("id", "title", "note", "published_at", "published_by",
                                "department")} | {"current": bool(row["current"])}


def _full(row: sqlite3.Row) -> dict[str, Any]:
    return _meta(row) | {
        "payload": json.loads(row["payload"]),
        "setup": json.loads(row["setup"]) if row["setup"] else None,
        "csv": row["csv"],
        "html": row["html"],
    }


def add_publication(title: str, note: str, by: str, payload: dict, setup: dict | None,
                    csv: str, html: str, department: str = "") -> dict[str, Any]:
    """Store a new version and make it live for its department."""
    with connect() as con:
        con.execute("UPDATE publications SET current = 0 WHERE department = ?", (department,))
        cur = con.execute(
            "INSERT INTO publications (title, note, published_at, published_by, current,"
            " department, payload, setup, csv, html) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)",
            (title, note, now(), by, department, json.dumps(payload),
             json.dumps(setup) if setup is not None else None, csv, html),
        )
        row = con.execute(f"SELECT {_META} FROM publications WHERE id = ?",
                          (cur.lastrowid,)).fetchone()
    return _meta(row)


def list_publications(department: str | None = None) -> list[dict[str, Any]]:
    with connect() as con:
        where, args = ("WHERE department = ? ", (department,)) if department is not None else ("", ())
        rows = con.execute(f"SELECT {_META}, payload FROM publications {where}"
                           "ORDER BY department COLLATE NOCASE, id DESC", args).fetchall()
    out = []
    for r in rows:
        m = _meta(r)
        m["summary"] = json.loads(r["payload"]).get("summary", {})
        out.append(m)
    return out


def get_publication(pub_id: int) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM publications WHERE id = ?", (pub_id,)).fetchone()
    return _full(row) if row else None


def live_publications() -> list[dict[str, Any]]:
    """Every department's live version, in full."""
    with connect() as con:
        rows = con.execute("SELECT * FROM publications WHERE current = 1 "
                           "ORDER BY department COLLATE NOCASE").fetchall()
    return [_full(r) for r in rows]


def set_current(pub_id: int) -> None:
    """Make a version live for its department (the department's previous one stops)."""
    with connect() as con:
        row = con.execute("SELECT department FROM publications WHERE id = ?",
                          (pub_id,)).fetchone()
        if row is None:
            raise StoreError("that version no longer exists")
        # Two steps: the one-live index is checked row by row.
        con.execute("UPDATE publications SET current = 0 WHERE department = ?",
                    (row["department"],))
        con.execute("UPDATE publications SET current = 1 WHERE id = ?", (pub_id,))


def withdraw(department: str) -> None:
    """Nothing live for one department: its people see 'not published yet'."""
    with connect() as con:
        con.execute("UPDATE publications SET current = 0 WHERE department = ?", (department,))


def delete_publication(pub_id: int) -> None:
    with connect() as con:
        row = con.execute("SELECT current FROM publications WHERE id = ?", (pub_id,)).fetchone()
        if row is None:
            raise StoreError("that version no longer exists")
        if row["current"]:
            raise StoreError("that is a live timetable -- make another version live first")
        con.execute("DELETE FROM publications WHERE id = ?", (pub_id,))


# --------------------------------------------------------------------------- #
# Drafts: generated, not yet published
# --------------------------------------------------------------------------- #

DRAFT_DAYS = 14


def add_draft(draft_id: str, department: str, user_id: int | None, setup: dict,
              meetings: list[dict], locked: list[list]) -> None:
    t = now()
    with connect() as con:
        con.execute("DELETE FROM drafts WHERE created_at < ?", (t - DRAFT_DAYS * 86400,))
        con.execute(
            "INSERT OR REPLACE INTO drafts (id, department, created_by, created_at, setup,"
            " meetings, locked) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (draft_id, department, user_id, t, json.dumps(setup), json.dumps(meetings),
             json.dumps(locked)),
        )


def get_draft(draft_id: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        return None
    return {
        "id": row["id"], "department": row["department"], "created_by": row["created_by"],
        "created_at": row["created_at"], "setup": json.loads(row["setup"]),
        "meetings": json.loads(row["meetings"]), "locked": json.loads(row["locked"]),
    }


# --------------------------------------------------------------------------- #
# Departments
# --------------------------------------------------------------------------- #


def list_departments(include_inactive: bool = False) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute("SELECT * FROM departments" + ("" if include_inactive
                           else " WHERE active = 1") + " ORDER BY code COLLATE NOCASE").fetchall()
    return [{"code": r["code"], "name": r["name"], "active": bool(r["active"])} for r in rows]


def get_department(code: str) -> dict[str, Any] | None:
    with connect() as con:
        r = con.execute("SELECT * FROM departments WHERE code = ?", (code,)).fetchone()
    return {"code": r["code"], "name": r["name"], "active": bool(r["active"])} if r else None


def save_department(code: str, name: str, active: bool = True) -> dict[str, Any]:
    code = " ".join((code or "").split())[:60]
    if not code:
        raise StoreError("a department needs a short name, e.g. AMCS")
    with connect() as con:
        con.execute(
            "INSERT INTO departments (code, name, active, created_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(code) DO UPDATE SET name = excluded.name, active = excluded.active",
            (code, (name or "").strip()[:120] or code, int(active), now()))
    return get_department(code)


# --------------------------------------------------------------------------- #
# Saved setups, kept per department
# --------------------------------------------------------------------------- #


class Conflict(StoreError):
    """Someone else saved this setup since it was opened."""


def _setup_meta(r: sqlite3.Row) -> dict[str, Any]:
    return {"id": str(r["id"]), "department": r["department"], "title": r["title"],
            "updated_by": r["updated_by"], "saved_at": r["updated_at"], "version": r["version"]}


def list_setups(department: str | None = None) -> list[dict[str, Any]]:
    with connect() as con:
        where, args = ("WHERE department = ?", (department,)) if department is not None else ("", ())
        rows = con.execute(f"SELECT * FROM setups {where} ORDER BY updated_at DESC", args)
        return [_setup_meta(r) | {"setup": json.loads(r["setup"])} for r in rows.fetchall()]


def get_setup(setup_id: int) -> dict[str, Any] | None:
    with connect() as con:
        r = con.execute("SELECT * FROM setups WHERE id = ?", (setup_id,)).fetchone()
    return _setup_meta(r) | {"setup": json.loads(r["setup"])} if r else None


def save_setup(department: str, title: str, setup: dict, by: str,
               version: int | None = None) -> tuple[dict[str, Any], bool]:
    """Create or update the setup called `title` in `department`.

    With `version` (the one the editor opened), a setup changed by someone
    else in the meantime is refused rather than overwritten.  Returns the new
    metadata and whether an existing setup was replaced.
    """
    with connect() as con:
        con.execute("BEGIN IMMEDIATE")
        r = con.execute("SELECT * FROM setups WHERE department = ? AND title = ?",
                        (department, title)).fetchone()
        if r is None:
            cur = con.execute(
                "INSERT INTO setups (department, title, setup, updated_by, updated_at)"
                " VALUES (?, ?, ?, ?, ?)", (department, title, json.dumps(setup), by, now()))
            setup_id, replaced = cur.lastrowid, False
        else:
            if version is not None and version != r["version"]:
                when = time.strftime("%d %b %H:%M", time.localtime(r["updated_at"]))
                raise Conflict(f"{r['updated_by'] or 'someone'} saved “{title}” at {when}, "
                               f"after you opened it -- open it again to see their changes, "
                               f"or save yours under another name")
            con.execute("UPDATE setups SET setup = ?, updated_by = ?, updated_at = ?,"
                        " version = version + 1 WHERE id = ?",
                        (json.dumps(setup), by, now(), r["id"]))
            setup_id, replaced = r["id"], True
        row = con.execute("SELECT * FROM setups WHERE id = ?", (setup_id,)).fetchone()
        return _setup_meta(row), replaced


def delete_setup(setup_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM setups WHERE id = ?", (setup_id,))


# --------------------------------------------------------------------------- #
# College-wide holds: times when no department may timetable anything
# --------------------------------------------------------------------------- #


def list_holds() -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute("SELECT * FROM college_holds ORDER BY day, start").fetchall()
    return [dict(r) for r in rows]


def add_hold(day: str, start: str, end: str, label: str) -> dict[str, Any]:
    with connect() as con:
        cur = con.execute("INSERT INTO college_holds (day, start, end, label) VALUES (?, ?, ?, ?)",
                          (day, start, end, label))
        return dict(con.execute("SELECT * FROM college_holds WHERE id = ?",
                                (cur.lastrowid,)).fetchone())


def delete_hold(hold_id: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM college_holds WHERE id = ?", (hold_id,))


# --------------------------------------------------------------------------- #
# The college lists of teachers and rooms
# --------------------------------------------------------------------------- #


def list_college_staff(include_inactive: bool = True) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute("SELECT * FROM college_staff" + ("" if include_inactive else
                           " WHERE active = 1") + " ORDER BY name COLLATE NOCASE").fetchall()
    return [{"id": r["id"], "name": r["name"], "kind": r["kind"], "department": r["department"],
             "active": bool(r["active"])} for r in rows]


def list_college_rooms(include_inactive: bool = True) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute("SELECT * FROM college_rooms" + ("" if include_inactive else
                           " WHERE active = 1") + " ORDER BY id COLLATE NOCASE").fetchall()
    return [{"id": r["id"], "kind": r["kind"], "capacity": r["capacity"],
             "building": r["building"], "facilities": json.loads(r["facilities"]),
             "active": bool(r["active"])} for r in rows]


def save_college_staff(rows: list[dict[str, Any]]) -> None:
    """Add or update teachers by id (an existing id keeps its id; the rest is replaced)."""
    t = now()
    with connect() as con:
        con.executemany(
            "INSERT INTO college_staff (id, name, kind, department, active, updated_at)"
            " VALUES (:id, :name, :kind, :department, :active, :t)"
            " ON CONFLICT(id) DO UPDATE SET name = excluded.name, kind = excluded.kind,"
            " department = excluded.department, active = excluded.active,"
            " updated_at = excluded.updated_at",
            [{**r, "active": int(r.get("active", True)), "t": t} for r in rows])


def save_college_rooms(rows: list[dict[str, Any]]) -> None:
    t = now()
    with connect() as con:
        con.executemany(
            "INSERT INTO college_rooms (id, kind, capacity, building, facilities, active,"
            " updated_at) VALUES (:id, :kind, :capacity, :building, :facilities, :active, :t)"
            " ON CONFLICT(id) DO UPDATE SET kind = excluded.kind, capacity = excluded.capacity,"
            " building = excluded.building, facilities = excluded.facilities,"
            " active = excluded.active, updated_at = excluded.updated_at",
            [{**r, "facilities": json.dumps(r.get("facilities") or []),
              "active": int(r.get("active", True)), "t": t} for r in rows])


# --------------------------------------------------------------------------- #
# Activity: who did what
# --------------------------------------------------------------------------- #

_log = logging.getLogger("ttgen.audit")


def audit(user: User | None, action: str, *, department: str | None = None,
          target: str = "", **detail: Any) -> None:
    """Record one change.  Never raises: losing a log line must not lose the change."""
    dept = department if department is not None else (user.department if user else "") or ""
    try:
        with connect() as con:
            con.execute(
                "INSERT INTO audit (at, user_id, username, department, action, target, detail)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (now(), user.id if user else None, user.username if user else "", dept,
                 action, str(target)[:200], json.dumps(detail, default=str)[:4000]))
    except sqlite3.Error:
        _log.exception("could not record %s", action)
    _log.info("%s %s dept=%s target=%s %s", user.username if user else "-", action,
              dept or "-", target, detail or "")


def list_audit(department: str | None = None, limit: int = 100,
               before: int | None = None) -> list[dict[str, Any]]:
    clauses, args = [], []
    if department is not None:
        clauses.append("department = ?")
        args.append(department)
    if before:
        clauses.append("id < ?")
        args.append(before)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as con:
        rows = con.execute(f"SELECT * FROM audit {where} ORDER BY id DESC LIMIT ?",
                           (*args, max(1, min(limit, 500)))).fetchall()
    return [dict(r) | {"detail": json.loads(r["detail"])} for r in rows]
