"""A demonstration college: seven departments, ready to click through.

AMCS is the real Semester-2 slice transcribed from the published timetable
(``data/amcs_sem2.yaml``).  The other six departments are **invented**: the
department and class names are the kind a college of engineering has, but
every subject code, teacher and room in them is made up for the demo and
describes no real person or timetable.

They are built to show what a real college needs from the site:

* a Science & Humanities pool (maths, physics, chemistry, English, economics)
  whose teachers each work in several departments;
* physics and chemistry labs that every first-year class shares;
* one AMCS lab (K502) that CSE also uses;
* lab batches, an elective pair in every Semester 6, and a tutor-ward hour.

``setups()`` builds the six invented setups (the same data as the
``data/demo_*.yaml`` files, which ``tt demo --write-setups`` regenerates), and
``seed()`` fills an empty site with the whole college.
"""

from __future__ import annotations

import csv
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from . import baseline as baseline_mod
from . import data as data_mod
from . import elsewhere, preflight, store, verify
from .model import TimetableModel

GRID = {
    "days": ["MON", "TUE", "WED", "THU", "FRI"],
    "periods": [
        {"id": 1, "start": "08:30", "end": "09:20"},
        {"id": 2, "start": "09:20", "end": "10:10"},
        {"id": 3, "start": "10:30", "end": "11:20"},
        {"id": 4, "start": "11:20", "end": "12:10"},
        {"id": 5, "start": "13:40", "end": "14:30"},
        {"id": 6, "start": "14:30", "end": "15:20"},
        {"id": 7, "start": "15:30", "end": "16:20"},
        {"id": 8, "start": "16:20", "end": "17:10"},
    ],
    "blocks": [[1, 2], [3, 4], [5, 6], [7, 8]],
}

SERVICE = "S&H"
DEPARTMENTS: dict[str, str] = {
    "AMCS": "Applied Mathematics and Computational Sciences",
    "CSE": "Computer Science and Engineering",
    "IT": "Information Technology",
    "ECE": "Electronics and Communication Engineering",
    "EEE": "Electrical and Electronics Engineering",
    "MECH": "Mechanical Engineering",
    "CIVIL": "Civil Engineering",
    SERVICE: "Science and Humanities",
}
HOLD = {"day": "FRI", "start": "16:20", "end": "17:10", "label": "Clubs and sports hour"}

# degree, building letter, subject-code letters, an extra lab borrowed from elsewhere
_DEPT = {
    "CSE":   ("B.E. Computer Science and Engineering", "E", "CS", ["K502"]),
    "IT":    ("B.Tech. Information Technology", "F", "IT", []),
    "ECE":   ("B.E. Electronics and Communication Engineering", "G", "EC", []),
    "EEE":   ("B.E. Electrical and Electronics Engineering", "N", "EE", []),
    "MECH":  ("B.E. Mechanical Engineering", "P", "ME", []),
    "CIVIL": ("B.E. Civil Engineering", "Q", "CE", []),
}

# Department subjects per semester: theory titles, then lab titles.
# Sem 2: 2 theory + 1 lab.  Sem 4: 4 + 2.  Sem 6: 3 + 2 electives + 2 labs.  Sem 8: 3 + 1.
_SUBJECTS: dict[str, dict[int, tuple[list[str], list[str]]]] = {
    "CSE": {
        2: (["Programming in C", "Digital Logic Design"], ["C Programming Laboratory"]),
        4: (["Data Structures", "Computer Organisation", "Operating Systems",
             "Database Management Systems"],
            ["Data Structures Laboratory", "Database Laboratory"]),
        6: (["Computer Networks", "Compiler Design", "Machine Learning",
             "Cloud Computing", "Information Security"],
            ["Networks Laboratory", "Machine Learning Laboratory"]),
        8: (["Distributed Systems", "Software Project Management", "Professional Ethics"],
            ["Big Data Laboratory"]),
    },
    "IT": {
        2: (["Problem Solving with Python", "Digital Systems"], ["Python Laboratory"]),
        4: (["Object Oriented Programming", "Data Structures and Algorithms",
             "Software Engineering", "Web Technology"],
            ["Java Laboratory", "Web Technology Laboratory"]),
        6: (["Data Communication and Networks", "Data Mining", "Mobile Application Development",
             "Internet of Things", "Human Computer Interaction"],
            ["Mobile Application Laboratory", "Data Mining Laboratory"]),
        8: (["Information Storage Management", "IT Service Management", "Cyber Law and Ethics"],
            ["DevOps Laboratory"]),
    },
    "ECE": {
        2: (["Circuit Theory", "Electronic Devices"], ["Electronic Devices Laboratory"]),
        4: (["Signals and Systems", "Analog Circuits", "Digital Electronics",
             "Electromagnetic Fields"],
            ["Analog Circuits Laboratory", "Digital Electronics Laboratory"]),
        6: (["Digital Signal Processing", "Microcontrollers", "Communication Systems",
             "VLSI Design", "Embedded Systems"],
            ["Signal Processing Laboratory", "Microcontrollers Laboratory"]),
        8: (["Wireless Communication", "Optical Communication", "Engineering Management"],
            ["Communication Systems Laboratory"]),
    },
    "EEE": {
        2: (["Electric Circuit Analysis", "Basic Electronics"], ["Electric Circuits Laboratory"]),
        4: (["Electrical Machines I", "Control Systems", "Measurements and Instrumentation",
             "Linear Integrated Circuits"],
            ["Electrical Machines Laboratory", "Control Systems Laboratory"]),
        6: (["Power Electronics", "Power System Analysis", "Electrical Machines II",
             "Renewable Energy Systems", "Electric Vehicles"],
            ["Power Electronics Laboratory", "Power Systems Laboratory"]),
        8: (["Power System Protection", "Electrical Drives", "Energy Management"],
            ["Drives and Simulation Laboratory"]),
    },
    "MECH": {
        2: (["Engineering Mechanics", "Manufacturing Processes"], ["Workshop Practice"]),
        4: (["Thermodynamics", "Strength of Materials", "Fluid Mechanics",
             "Kinematics of Machinery"],
            ["Fluid Mechanics Laboratory", "Machine Drawing Laboratory"]),
        6: (["Heat Transfer", "Design of Machine Elements", "Dynamics of Machinery",
             "Robotics", "Additive Manufacturing"],
            ["Heat Transfer Laboratory", "Computer Aided Design Laboratory"]),
        8: (["Industrial Engineering", "Automobile Engineering", "Operations Management"],
            ["Computer Aided Manufacturing Laboratory"]),
    },
    "CIVIL": {
        2: (["Mechanics of Solids", "Construction Materials"], ["Surveying Practice"]),
        4: (["Structural Analysis I", "Surveying", "Fluid Mechanics and Hydraulics",
             "Concrete Technology"],
            ["Survey Laboratory", "Concrete Laboratory"]),
        6: (["Design of Reinforced Concrete", "Geotechnical Engineering",
             "Transportation Engineering", "Remote Sensing", "Green Buildings"],
            ["Geotechnical Laboratory", "Computer Aided Structural Design Laboratory"]),
        8: (["Construction Management", "Estimation and Costing", "Environmental Engineering"],
            ["Environmental Engineering Laboratory"]),
    },
}

# Invented names.  They are assigned in order: the first 17 to Science &
# Humanities, then 10 to each department.
_FIRST = """ARUN BHARATHI CHANDRA DEEPA ELANGO FATHIMA GANESH HARINI ILANGO JAYA KARTHIK LATHA
MANOJ NANDHINI OVIYA PRABHU RAMYA SARAVANAN TAMIL UMA VASANTH YAMUNA ANBU BHUVANA CHITRA DINESH
ESWARI GOPAL HEMA INDIRA JEEVA KAVITHA LOKESH MEENA NAVEEN PADMA RAJESH SANGEETHA THILAK USHA
VIGNESH YOGESH AKILA BALAJI CHARU DIVYA EZHIL GEETHA HARISH ISAI JOTHI KALAI LAVANYA MADHAN
NIRMALA PAVITHRA RAGHU SELVI THENMOZHI UDHAY VANI YUVARAJ ABIRAMI BOOPATHI CELINE DHARANI
ELAVARASI GOKUL HAMSA INIYAN JANSI KIRAN LEELA MURUGAN NITHYA PRIYA RANJITH SUDHAKAR TULASI
VARUN VIDHYA ASHOK BRINDHA DEVI GOMATHI KANNAN MALAR PANDIAN REVATHI SIVA VALLI""".split()
_INITIALS = "KMPRSTV"


def _names() -> list[str]:
    return [f"{first} DEMO {_INITIALS[i % len(_INITIALS)]}" for i, first in enumerate(_FIRST)]


def _sid(name: str) -> str:
    return name.replace(" ", "_")


_NAMES = _names()
# The Science & Humanities pool: role -> names
_POOL = {
    "maths": _NAMES[0:4], "english": _NAMES[4:7], "physics": _NAMES[7:9],
    "chemistry": _NAMES[9:11], "physics_lab": _NAMES[11:13], "chemistry_lab": _NAMES[13:15],
    "economics": _NAMES[15:17],
}
_ORDER = list(_DEPT)


def _dept_staff(dept: str) -> list[str]:
    start = 17 + 10 * _ORDER.index(dept)
    return _NAMES[start:start + 10]


SHARED_LABS = {
    "physics": ["PHY_LAB_1", "PHY_LAB_2"],
    "chemistry": ["CHEM_LAB_1", "CHEM_LAB_2"],
}


def build(dept: str) -> dict[str, Any]:
    """The setup for one invented department, as the builder and the CLI read it."""
    degree, block, letters, borrowed = _DEPT[dept]
    k = _ORDER.index(dept)
    own = _dept_staff(dept)
    load: dict[str, int] = {n: 0 for n in own}
    used: dict[str, str] = {}                    # every teacher this setup names

    def take(hours: int, avoid: tuple[str, ...] = ()) -> str:
        """The least-loaded teacher of the department (ties: list order)."""
        name = min((n for n in own if n not in avoid), key=lambda n: (load[n], own.index(n)))
        load[name] += hours
        used[_sid(name)] = name
        return _sid(name)

    def pool(role: str, offset: int = 0) -> str:
        names = _POOL[role]
        name = names[(k + offset) % len(names)]
        used[_sid(name)] = name
        return _sid(name)

    labs = [f"{block}50{i}" for i in (1, 2)] + (borrowed or [f"{block}503"])
    rooms: list[dict[str, Any]] = [
        {"id": f"{block}10{i}", "kind": "classroom", "capacity": 70, "building": block}
        for i in (1, 2, 3, 4, 5)                 # four home rooms and a spare for electives
    ]
    rooms += [{"id": r, "kind": "lab", "capacity": 30, "building": r[0]} for r in labs]
    rooms += [{"id": r, "kind": "lab", "capacity": 30, "building": "S"}
              for pair in SHARED_LABS.values() for r in pair]

    groups, courses = [], []

    def theory(code, title, gid, hours, staff, **extra):
        courses.append({"code": code, "title": title, "group": gid, "kind": "theory",
                        "hours": hours, "sections": [{"staff": [staff]}], **extra})

    def lab(code, title, gid, hours, pair, where):
        courses.append({"code": code, "title": title, "group": gid, "kind": "lab",
                        "hours": hours, "rooms": where,
                        "sections": [{"staff": [s], "seats": 30} for s in pair]})

    for n, sem in enumerate((2, 4, 6, 8)):
        gid = f"{dept}-S{sem}"
        groups.append({"id": gid, "name": f"{degree} - Sem {sem}", "strength": 60,
                       "home_room": f"{block}10{n + 1}"})
        titles, lab_titles = _SUBJECTS[dept][sem]
        code = lambda i, s=sem: f"25{letters}{s}{i}"      # e.g. 25CS41
        if sem == 2:
            theory("25MA21", "Calculus and Linear Algebra", gid, 4, pool("maths"))
            theory("25PH21", "Engineering Physics", gid, 3, pool("physics"))
            theory("25CY21", "Engineering Chemistry", gid, 3, pool("chemistry"))
            theory("25EN21", "Technical English", gid, 3, pool("english"))
            theory(code(1), titles[0], gid, 4, take(4))
            theory(code(2), titles[1], gid, 3, take(3))
            theory("25GE21", "Engineering Graphics", gid, 3, take(3))
            lab("25PH22", "Physics Laboratory", gid, 2,
                [_use(used, n) for n in _POOL["physics_lab"]], SHARED_LABS["physics"])
            lab("25CY22", "Chemistry Laboratory", gid, 2,
                [_use(used, n) for n in _POOL["chemistry_lab"]], SHARED_LABS["chemistry"])
        elif sem == 4:
            theory("25MA41", "Probability and Statistics", gid, 4, pool("maths", 2))
            theory("25EN41", "Professional Communication", gid, 2, pool("english", 1))
            for i, (title, hours) in enumerate(zip(titles, (4, 4, 4, 3)), start=1):
                theory(code(i), title, gid, hours, take(hours))
        elif sem == 6:
            theory("25HS61", "Economics for Engineers", gid, 3, pool("economics"))
            for i, title in enumerate(titles[:3], start=1):
                theory(code(i), title, gid, 4, take(4))
            # Professional elective: the class splits between two subjects at the same time.
            first = take(3)
            theory(code(4), titles[3], gid, 3, first, basket="PE1", students=30)
            theory(code(5), titles[4], gid, 3, take(3, avoid=(used[first],)),
                   basket="PE1", students=30)
        else:
            for i, (title, hours) in enumerate(zip(titles, (4, 4, 3)), start=1):
                theory(code(i), title, gid, hours, take(hours))
        for i, title in enumerate(lab_titles, start=7):
            a = take(4)
            lab(code(i), title, gid, 4, [a, take(4, avoid=(used[a],))], labs)
        if sem == 6:
            a = take(2)
            lab(code(9), "Mini Project", gid, 2, [a, take(2, avoid=(used[a],))], labs)
        if sem == 8:
            a = take(6)
            lab(code(9), "Project Work", gid, 6, [a, take(6, avoid=(used[a],))], labs)
        courses.append({"code": "TWM", "title": "Tutor Ward Meeting", "group": gid,
                        "kind": "activity", "hours": 1, "pin": ["WED:6"],
                        "sections": [{"staff": [_sid(own[n])]}]})
        used[_sid(own[n])] = own[n]
        load[own[n]] += 1

    service = {_sid(n) for names in _POOL.values() for n in names}
    staff = [{"id": sid, "name": name, **({"kind": "other_dept"} if sid in service else {})}
             for sid, name in sorted(used.items(), key=lambda kv: (kv[0] in service, kv[0]))]
    return {
        "name": f"DEMO {dept} - even semester",
        "department": dept,
        "grid": GRID,
        "blocked_slots": [],
        "rooms": rooms,
        "staff": staff,
        "groups": groups,
        "courses": courses,
    }


def _use(used: dict[str, str], name: str) -> str:
    used[_sid(name)] = name
    return _sid(name)


def setups() -> dict[str, dict[str, Any]]:
    """Every invented department's setup, in the order they are published."""
    return {dept: build(dept) for dept in _ORDER}


_HEADER = """\
# DEMO DATA -- INVENTED.  Not a real timetable and not real people.
#
# {full} as a college of engineering might run it: four classes
# (Semesters 2, 4, 6 and 8), lab batches, an elective pair in Semester 6 and a
# tutor-ward hour.  Teachers named "... DEMO X" are made up.  The Science and
# Humanities teachers and the physics and chemistry labs are shared with the
# other demo departments, under the same ids, so the site keeps them clear of
# each other.
#
# Generated by `tt demo --write-setups` from src/ttgen/demo.py -- edit that,
# not this file.

"""


def setup_text(dept: str) -> str:
    return _HEADER.format(full=DEPARTMENTS[dept]) + yaml.safe_dump(
        build(dept), sort_keys=False, allow_unicode=True, width=110)


def setup_path(folder: Path, dept: str) -> Path:
    return folder / f"demo_{dept.lower()}.yaml"


def write_setups(folder: Path) -> list[Path]:
    out = []
    for dept in _ORDER:
        path = setup_path(folder, dept)
        path.write_text(setup_text(dept), encoding="utf-8")
        out.append(path)
    return out


# --------------------------------------------------------------------------- #
# Filling an empty site
# --------------------------------------------------------------------------- #


class DemoError(RuntimeError):
    pass


def _username(name: str, taken: set[str]) -> str:
    base = ".".join(name.lower().replace(" demo ", " ").split())[:50]
    out, n = base, 2
    while out in taken:
        out, n = f"{base}{n}", n + 1
    taken.add(out)
    return out


def seed(amcs_path: Path, *, time_limit: float = 30.0, password: str | None = None,
         only: list[str] | None = None,
         say: Callable[[str], None] = lambda _msg: None) -> dict[str, Any]:
    """Fill an EMPTY site with the demo college and return what was made.

    Departments, the college lists, a college-wide hold, a generated and
    published timetable per department (each fitted around the ones before
    it), and logins for a college administrator, every department's office,
    every teacher and a few students per class.  All logins share `password`.
    """
    from . import publish
    from .web import with_others

    if store.count_users() or store.list_publications():
        raise DemoError("this site already has accounts or timetables -- the demo only "
                        "loads into an empty one (point TTGEN_HOME at a new folder)")
    password = password or store.temp_password()
    if problem := store.password_problem(password):
        raise DemoError(f"password: {problem}")
    hashed = store.hash_password(password)

    raws: dict[str, dict[str, Any]] = {}
    for dept in ["AMCS", *_ORDER]:
        if only and dept not in only:
            continue
        raws[dept] = (yaml.safe_load(amcs_path.read_text(encoding="utf-8")) if dept == "AMCS"
                      else build(dept))

    logins: list[dict[str, str]] = []
    taken: set[str] = set()

    def account(username: str, name: str, role: str, department: str | None, **link) -> store.User:
        user = store.create_user(username, name, role, password, hashed=hashed,
                                 must_change=False, department=department, **link)
        logins.append({"username": username, "name": name, "role": role,
                       "department": department or "", "password": password})
        return user

    taken.add("principal")
    boss = account("principal", "College Administrator", "admin", None)

    for code, full in DEPARTMENTS.items():
        if code in raws or code == SERVICE:
            store.save_department(code, full)

    # The college lists: every teacher and room any setup names, once.
    service = {_sid(n) for names in _POOL.values() for n in names}
    staff_rows: dict[str, dict[str, Any]] = {}
    room_rows: dict[str, dict[str, Any]] = {}
    for dept, raw in raws.items():
        for s in raw["staff"]:
            home = SERVICE if s["id"] in service else dept
            if s.get("kind") == "other_dept" and s["id"] not in service:
                home = ""                         # AMCS's visitors from elsewhere
            staff_rows.setdefault(s["id"], {
                "id": s["id"], "name": s.get("name", s["id"]),
                "kind": "visiting" if s.get("kind") == "visiting" else "internal",
                "department": home})
        for r in raw["rooms"]:
            room_rows.setdefault(r["id"], {
                "id": r["id"], "kind": r.get("kind", "classroom"),
                "capacity": int(r.get("capacity", 40)),
                "building": r.get("building", r["id"][:1]),
                "facilities": list(r.get("facilities", []))})
    store.save_college_staff(list(staff_rows.values()))
    store.save_college_rooms(list(room_rows.values()))
    store.add_hold(HOLD["day"], HOLD["start"], HOLD["end"], HOLD["label"])
    store.audit(boss, "loaded the demo college", department="",
                target=f"{len(raws)} departments")

    published = []
    for dept, raw in raws.items():
        say(f"{dept}: generating (up to {int(time_limit)}s)...")
        inst, _found = with_others(data_mod.from_dict(raw))
        problems = preflight.check(inst)
        if problems:
            raise DemoError(f"{dept} cannot be scheduled: {problems[0]}")
        sol = TimetableModel(inst).solve(time_limit=time_limit, workers=8)
        if not sol.ok:
            raise DemoError(f"{dept}: no timetable found in {int(time_limit)}s "
                            f"({sol.status}) -- try a longer --time")
        wrong = verify.verify(inst, sol)
        if wrong:
            raise DemoError(f"{dept}: the checker rejected the timetable: {wrong[0]}")
        payload = publish.snapshot(inst, sol, set())
        clashes = elsewhere.clashes(payload, publish.others(dept))
        if clashes:
            raise DemoError(f"{dept} clashes with a live timetable: {clashes[0]}")
        text_csv, html = publish._render(inst, sol, set())
        setup = dict(raw) | {
            "department": dept,
            "timetable": baseline_mod.to_rows(baseline_mod.from_meetings(sol.meetings, set()))}
        meta = store.add_publication(raw["name"], "Demo data", boss.name, payload, setup,
                                     text_csv, html, department=dept)
        store.save_setup(dept, raw["name"], setup, boss.name)
        store.audit(boss, "published", department=dept, target=f"version {meta['id']}",
                    title=meta["title"])
        published.append({"department": dept, "classes": len(inst.groups),
                          "seconds": round(sol.wall_time, 1), "status": sol.status})
        say(f"{dept}: published ({sol.status.lower()}, {sol.wall_time:.0f}s)")

        account(_username(f"{dept} office", taken), f"{dept} Office", "admin", dept)
        for g in raw["groups"]:
            n_batches = max((len(c.get("sections") or [1]) for c in raw["courses"]
                             if c["group"] == g["id"]), default=1)
            electives = sorted(c["code"] for c in raw["courses"]
                               if c["group"] == g["id"] and c.get("basket"))
            for i in (1, 2, 3):
                pick = [electives[(i - 1) % len(electives)]] if electives else None
                account(_username(f"{g['id']} {i:02d}", taken), f"Student {i} of {g['id']}",
                        "student", dept, group_id=g["id"],
                        batch=((i - 1) % n_batches) + 1 if n_batches > 1 else None,
                        electives=pick)

    for sid, row in staff_rows.items():
        account(_username(row["name"], taken), row["name"], "teacher",
                row["department"] or None, staff_id=sid)

    path = store.db_path().parent / "demo-logins.csv"
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, ["username", "name", "role", "department", "password"])
        w.writeheader()
        w.writerows(logins)
    return {"published": published, "logins": len(logins), "logins_file": path,
            "password": password, "admin": "principal"}

