"""Instance model: what a timetabling problem *is*, before any solving happens.

Everything here is plain data loaded from YAML.  Deliberately, staff are
*already assigned* to courses (that is how PSG works -- the department fixes
who teaches what, then asks for a timetable).  So the solver decides WHEN and
WHERE, never WHO.  Keeping teacher-assignment out is the single biggest reason
this stays tractable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from typing import Any, Iterable, Literal

import yaml

from .config import Grid, Weights

CourseKind = Literal["theory", "lab", "activity"]

RoomKind = str  # "classroom", "lab", "seminar", ... free-form, matched by name

# Group settings from the old per-day free-period model, refused on load.
_PER_DAY_GROUP_KEYS = {"min_periods_per_day", "max_periods_per_day", "free_policy"}


class InstanceError(ValueError):
    """Raised for data that is malformed or self-contradictory."""


# --------------------------------------------------------------------------- #
# Entities
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Room:
    id: str
    kind: RoomKind = "classroom"
    capacity: int = 999
    building: str = ""
    facilities: frozenset[str] = frozenset()

    def suits(self, kind: RoomKind, seats: int, needs: Iterable[str]) -> bool:
        return (
            self.kind == kind
            and self.capacity >= seats
            and set(needs).issubset(self.facilities)
        )


@dataclass(frozen=True)
class Staff:
    id: str
    name: str
    kind: str = "internal"          # internal | other_dept | visiting
    unavailable: frozenset[tuple[str, int]] = frozenset()
    max_periods_per_day: int = 6
    prefer_few_days: bool = False   # visiting faculty: cluster onto few days
    # Longest unbroken run of teaching periods, counted in grid order (short
    # breaks do not reset it).  0 means no limit.
    max_consecutive: int = 0


@dataclass(frozen=True)
class Group:
    """A cohort of students that must never be in two places at once."""

    id: str
    name: str
    strength: int = 40
    # The class's own lecture hall.  Every whole-class theory and activity
    # period is held here; only labs, electives and subjects with a fixed
    # room of their own go elsewhere.
    home_room: str | None = None
    # Free periods are a weekly quantity, never a daily one: the solver places
    # the class's teaching hours and every slot left over is free.  There is
    # deliberately no per-day minimum or maximum for a class.


@dataclass(frozen=True)
class Section:
    """One parallel stream of a course.

    A theory course has exactly one section.  A lab that splits the class into
    three batches has three sections, all running in the same slot, each with
    its own staff and its own room.
    """

    index: int
    staff: tuple[str, ...]
    room_kind: RoomKind = "classroom"
    needs: frozenset[str] = frozenset()
    seats: int = 0                  # 0 -> derived from group strength / n_sections
    rooms: tuple[str, ...] = ()     # if set, the only rooms this section may use


@dataclass(frozen=True)
class Course:
    code: str
    title: str
    group: str
    kind: CourseKind
    hours: int
    sections: tuple[Section, ...]
    basket: str | None = None       # elective basket: members share their slots
    pins: tuple[tuple[str, int], ...] = ()   # (day, period) forced to be occupied
    forbidden: frozenset[tuple[str, int]] = frozenset()
    max_per_day: int = 1            # theory only; labs use one *block* per day
    consecutive: bool = False       # same-day meetings must be adjacent periods
    students: int = 0               # enrolment; 0 -> the whole class attends

    @property
    def uid(self) -> str:
        return f"{self.group}:{self.code}"

    @property
    def is_lab(self) -> bool:
        return self.kind == "lab"


@dataclass
class Instance:
    name: str
    grid: Grid
    rooms: dict[str, Room]
    staff: dict[str, Staff]
    groups: dict[str, Group]
    courses: list[Course]
    weights: Weights = field(default_factory=Weights)
    blocked_slots: frozenset[tuple[str, int]] = frozenset()   # college-wide holds
    # Which department this timetable is for.  Each department has its own
    # live timetable; teachers and rooms shared with another department keep
    # clear of the periods they already have there (see `elsewhere`).
    department: str = ""
    # The most free periods any class may have in a week (None: no limit).
    # Every period of the week a class is not taught counts, first and last
    # periods of a day included.  The number is fixed by the hours, not by the
    # solver, so a setup over the limit is refused before solving.
    max_free_per_week: int | None = None
    # Filled in at solve time from the other departments' live timetables:
    # staff/room id -> {(day, period): elsewhere.Taken}.  Never read from a file.
    taken_staff: dict[str, dict[tuple[str, int], Any]] = field(default_factory=dict)
    taken_rooms: dict[str, dict[tuple[str, int], Any]] = field(default_factory=dict)

    def closed_for_staff(self, staff_id: str) -> frozenset[tuple[str, int]]:
        """Slots a teacher cannot teach here: their own unavailability plus
        periods they already teach in another department."""
        own = self.staff[staff_id].unavailable
        taken = self.taken_staff.get(staff_id)
        return own | frozenset(taken) if taken else own

    # -- derived views ----------------------------------------------------- #

    def courses_of(self, group_id: str) -> list[Course]:
        return [c for c in self.courses if c.group == group_id]

    def courses_of_staff(self, staff_id: str) -> list[tuple[Course, Section]]:
        return [
            (c, s)
            for c in self.courses
            for s in c.sections
            if staff_id in s.staff
        ]

    def seats_for(self, course: Course, section: Section) -> int:
        if section.seats:
            return section.seats
        # An elective only seats the students who chose it; anything else
        # seats the whole class.
        strength = course.students or self.groups[course.group].strength
        if course.is_lab and len(course.sections) > 1:
            # the attendees split into parallel batches, one per section
            return -(-strength // len(course.sections))   # ceil
        return strength

    def demand(self, group_id: str) -> int:
        """Periods a week the class is taught (an elective basket counts once)."""
        return sum(unit[0].hours for unit in self.occupancy_units(group_id))

    def free_periods(self, group_id: str) -> int:
        """Free periods a week: whatever the teaching does not fill."""
        return self.grid.n_slots - len(self.blocked_slots) - self.demand(group_id)

    def home_room_of(self, course: Course, section: Section) -> str | None:
        """The class's home room, if this section is bound to it.

        Only a whole-class meeting sits in the home room.  A lab batch, an
        elective (its students split across parallel rooms) or a subject that
        names its own room is placed by its own rules.
        """
        grp = self.groups.get(course.group)
        if (
            grp is None
            or not grp.home_room
            or course.is_lab
            or course.basket
            or course.students
            or section.rooms
            or len(course.sections) > 1
        ):
            return None
        room = self.rooms.get(grp.home_room)
        if room is None or room.kind != section.room_kind:
            return None
        return grp.home_room

    def candidate_rooms(self, course: Course, section: Section) -> list[str]:
        seats = self.seats_for(course, section)
        pool: Iterable[Room]
        home = self.home_room_of(course, section)
        if home:
            pool = [self.rooms[home]]
        elif section.rooms:
            pool = [self.rooms[r] for r in section.rooms if r in self.rooms]
        else:
            pool = self.rooms.values()
        return [r.id for r in pool if r.suits(section.room_kind, seats, section.needs)]

    def baskets(self, group_id: str) -> dict[str, list[Course]]:
        out: dict[str, list[Course]] = {}
        for c in self.courses_of(group_id):
            if c.basket:
                out.setdefault(c.basket, []).append(c)
        return out

    def occupancy_units(self, group_id: str) -> list[list[Course]]:
        """Things that consume a slot in this group's grid.

        A standalone course is one unit.  A whole elective basket is *also*
        one unit -- its members run simultaneously in different rooms and the
        students split between them, so together they eat a single period.
        """
        units: list[list[Course]] = []
        seen: set[str] = set()
        for c in self.courses_of(group_id):
            if c.basket:
                if c.basket in seen:
                    continue
                seen.add(c.basket)
                units.append(self.baskets(group_id)[c.basket])
            else:
                units.append([c])
        return units


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #


def _slot_list(raw: Any, grid: Grid, where: str) -> frozenset[tuple[str, int]]:
    """Parse ``[[MON, 1], [MON, 2]]`` or ``["MON:1-4", "FRI:*"]`` into slots."""
    if not raw:
        return frozenset()
    out: set[tuple[str, int]] = set()
    for item in raw:
        if isinstance(item, str):
            day, _, spec = item.partition(":")
            day = day.strip().upper()
            if day not in grid.days:
                raise InstanceError(f"{where}: unknown day {day!r}")
            spec = spec.strip() or "*"
            if spec == "*":
                periods = list(grid.periods)
            elif "-" in spec:
                lo, hi = (int(x) for x in spec.split("-", 1))
                periods = [p for p in grid.periods if lo <= p <= hi]
            else:
                periods = [int(x) for x in spec.split(",")]
            for p in periods:
                if p not in grid.periods:
                    raise InstanceError(f"{where}: period {p} outside the grid")
                out.add((day, p))
        else:
            day, p = item
            day = str(day).upper()
            if day not in grid.days:
                raise InstanceError(f"{where}: unknown day {day!r}")
            if int(p) not in grid.periods:
                raise InstanceError(f"{where}: period {p} outside the grid")
            out.add((day, int(p)))
    return frozenset(out)


def _room_list(raw: dict) -> tuple[str, ...]:
    """``room: M201`` or ``rooms: [J510, J511]`` -> a tuple of room ids."""
    got = raw.get("rooms")
    if got is None:
        got = raw.get("room")
    if not got:
        return ()
    if isinstance(got, str):
        got = [got]
    return tuple(str(r) for r in got)


def load(path: str | Path) -> Instance:
    raw = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    return from_dict(raw)


def _optional_int(raw: Any, where: str) -> int | None:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise InstanceError(f"{where}: expected a whole number, got {raw!r}") from None
    if value < 0:
        raise InstanceError(f"{where}: cannot be negative")
    return value


def _clock(raw: Any, where: str) -> int:
    """``"08:30"`` -> minutes after midnight, refusing anything else."""
    text = str(raw).strip()
    hh, sep, mm = text.partition(":")
    if not (sep and hh.isdigit() and mm.isdigit() and len(mm) == 2
            and int(hh) < 24 and int(mm) < 60):
        raise InstanceError(f"{where}: {raw!r} is not a time like 08:30")
    return int(hh) * 60 + int(mm)


def _grid(g: dict) -> Grid:
    """Build the week from a setup's ``grid`` and refuse one that makes no sense.

    Period times matter beyond printing: other departments' bookings are
    matched by clock time, so a period with no real time would silently stop
    shared teachers and rooms from being protected.
    """
    default = Grid()
    days = [str(d).strip().upper() for d in g.get("days", default.days)]
    if not days:
        raise InstanceError("grid: the week needs at least one day")
    if len(set(days)) != len(days):
        raise InstanceError(f"grid: a day is listed twice in {days}")

    if "periods" in g:
        periods, times = [], {}
        for p in g["periods"]:
            try:
                pid = int(p["id"])
            except (KeyError, TypeError, ValueError):
                raise InstanceError(f"grid: every period needs a whole-number id, got {p!r}") from None
            if pid in times:
                raise InstanceError(f"grid: period {pid} is listed twice")
            where = f"grid: period {pid}"
            start, end = _clock(p.get("start"), where), _clock(p.get("end"), where)
            if start >= end:
                raise InstanceError(f"{where} must end after it starts "
                                    f"({p.get('start')}-{p.get('end')})")
            periods.append(pid)
            times[pid] = (str(p["start"]).strip(), str(p["end"]).strip())
        if not periods:
            raise InstanceError("grid: the day needs at least one period")
        spans = sorted((_clock(s, ""), _clock(e, ""), pid) for pid, (s, e) in times.items())
        for (_s1, e1, a), (s2, _e2, b) in pairwise(spans):
            if s2 < e1:
                raise InstanceError(f"grid: periods {a} and {b} overlap in time")
    else:
        periods, times = list(default.periods), dict(default.times)

    if "blocks" in g:
        blocks, used = [], set()
        for b in g["blocks"]:
            pair = tuple(int(x) for x in b)
            if len(pair) != 2:
                raise InstanceError(f"grid: a lab block is two periods, got {list(b)}")
            missing = [p for p in pair if p not in times]
            if missing:
                raise InstanceError(f"grid: lab block {list(pair)} uses period {missing[0]}, "
                                    f"which is not in the day")
            if periods.index(pair[1]) != periods.index(pair[0]) + 1:
                raise InstanceError(f"grid: lab block {list(pair)} must be two adjacent "
                                    f"periods, in order")
            if used & set(pair):
                raise InstanceError(f"grid: lab block {list(pair)} overlaps another block")
            used |= set(pair)
            blocks.append(pair)
    else:
        blocks = [b for b in default.blocks if b[0] in times and b[1] in times]

    return Grid(days=days, periods=periods, times=times, blocks=blocks)


def from_dict(raw: dict) -> Instance:
    grid = _grid(raw.get("grid") or {})

    rooms: dict[str, Room] = {}
    for r in raw.get("rooms", []):
        room = Room(
            id=r["id"],
            kind=r.get("kind", "classroom"),
            capacity=int(r.get("capacity", 999)),
            building=r.get("building", r["id"][:1]),
            facilities=frozenset(r.get("facilities", [])),
        )
        if room.id in rooms:
            raise InstanceError(f"duplicate room id {room.id!r}")
        rooms[room.id] = room

    staff: dict[str, Staff] = {}
    for s in raw.get("staff", []):
        sid = s["id"]
        member = Staff(
            id=sid,
            name=s.get("name", sid),
            kind=s.get("kind", "internal"),
            unavailable=_slot_list(s.get("unavailable"), grid, f"staff {sid}"),
            max_periods_per_day=int(s.get("max_periods_per_day", 6)),
            prefer_few_days=bool(s.get("prefer_few_days", s.get("kind") == "visiting")),
            max_consecutive=int(s.get("max_consecutive") or 0),
        )
        if sid in staff:
            raise InstanceError(f"duplicate staff id {sid!r}")
        staff[sid] = member

    groups: dict[str, Group] = {}
    for gr in raw.get("groups", []):
        # Refused rather than ignored: a file that asks for a daily cap must
        # not quietly get a timetable without one.
        legacy = sorted(set(gr) & _PER_DAY_GROUP_KEYS)
        if legacy:
            raise InstanceError(
                f"group {gr['id']!r}: remove {', '.join(legacy)} -- free periods "
                f"are counted per week, not per day, so per-day class limits no "
                f"longer exist"
            )
        grp = Group(
            id=gr["id"],
            name=gr.get("name", gr["id"]),
            strength=int(gr.get("strength", 40)),
            home_room=gr.get("home_room") or None,
        )
        if grp.id in groups:
            raise InstanceError(f"duplicate group id {grp.id!r}")
        groups[grp.id] = grp

    courses: list[Course] = []
    for c in raw.get("courses", []):
        kind: CourseKind = c.get("kind", "theory")
        default_room = "lab" if kind == "lab" else "classroom"
        secs = c.get("sections") or [{}]
        # `rooms` (or a single `room`) on the course applies to every section;
        # a section may name its own instead.
        course_rooms = _room_list(c)
        sections = tuple(
            Section(
                index=i,
                staff=tuple(s.get("staff", []) if isinstance(s, dict) else s),
                room_kind=(s.get("room_kind", default_room) if isinstance(s, dict) else default_room),
                needs=frozenset(s.get("needs", []) if isinstance(s, dict) else []),
                seats=int(s.get("seats", 0)) if isinstance(s, dict) else 0,
                rooms=(_room_list(s) if isinstance(s, dict) else ()) or course_rooms,
            )
            for i, s in enumerate(secs)
        )
        hours = int(c["hours"])
        # Default: the fewest meetings per day that still fit the hours into
        # the week -- 1 for a 5-hour subject, 2 for a 6-hour one.
        spread = max(1, -(-hours // len(grid.days)))
        course = Course(
            code=c["code"],
            title=c.get("title", c["code"]),
            group=c["group"],
            kind=kind,
            hours=hours,
            sections=sections,
            basket=c.get("basket"),
            pins=tuple(sorted(_slot_list(c.get("pin"), grid, f"course {c['code']}"))),
            forbidden=_slot_list(c.get("forbid"), grid, f"course {c['code']}"),
            max_per_day=int(c.get("max_per_day", spread)),
            consecutive=bool(c.get("consecutive", False)),
            students=int(c.get("students", 0)),
        )
        courses.append(course)

    inst = Instance(
        name=raw.get("name", "timetable"),
        department=" ".join(str(raw.get("department") or "").split())[:60],
        grid=grid,
        rooms=rooms,
        staff=staff,
        groups=groups,
        courses=courses,
        weights=Weights.from_dict(raw.get("weights")),
        blocked_slots=_slot_list(raw.get("blocked_slots"), grid, "blocked_slots"),
        max_free_per_week=_optional_int(raw.get("max_free_per_week"), "max_free_per_week"),
    )
    validate(inst)
    return inst


# --------------------------------------------------------------------------- #
# Validation -- catch data errors here, not as a mysterious INFEASIBLE
# --------------------------------------------------------------------------- #


def validate(inst: Instance) -> None:
    errs: list[str] = []
    seen: set[str] = set()

    for g in inst.groups.values():
        if not g.home_room:
            continue
        room = inst.rooms.get(g.home_room)
        if room is None:
            errs.append(f"class {g.id}: home room {g.home_room!r} is not in the room list")
        elif room.kind == "lab":
            errs.append(f"class {g.id}: home room {g.home_room} is a lab, not a classroom")
        elif room.capacity < g.strength:
            errs.append(
                f"class {g.id}: home room {g.home_room} seats {room.capacity} but the "
                f"class has {g.strength} students"
            )

    for sid, member in inst.staff.items():
        if member.max_consecutive < 0:
            errs.append(f"staff {sid}: max_consecutive must be >= 0 (0 means no limit)")

    for c in inst.courses:
        if c.uid in seen:
            errs.append(f"duplicate course {c.code!r} in group {c.group!r}")
        seen.add(c.uid)

        if c.group not in inst.groups:
            errs.append(f"{c.uid}: unknown group {c.group!r}")
        if c.hours < 1:
            errs.append(f"{c.uid}: hours must be >= 1")
        if c.is_lab and c.hours % 2:
            errs.append(f"{c.uid}: lab has {c.hours}h; labs run in 2-period blocks")
        if not c.sections:
            errs.append(f"{c.uid}: no sections")

        for s in c.sections:
            if not s.staff:
                errs.append(f"{c.uid} section {s.index}: no staff assigned")
            if len(set(s.staff)) != len(s.staff):
                errs.append(f"{c.uid} section {s.index}: a staff member is listed twice")
            for sid in s.staff:
                if sid not in inst.staff:
                    errs.append(f"{c.uid} section {s.index}: unknown staff {sid!r}")
            unknown_rooms = [r for r in s.rooms if r not in inst.rooms]
            if unknown_rooms:
                errs.append(
                    f"{c.uid} section {s.index}: room(s) {', '.join(unknown_rooms)} "
                    f"are not in the room list"
                )
            elif s.rooms and c.group in inst.groups and not inst.candidate_rooms(c, s):
                errs.append(
                    f"{c.uid} section {s.index}: none of its rooms "
                    f"({', '.join(s.rooms)}) is a {s.room_kind} with >= "
                    f"{inst.seats_for(c, s)} seats and facilities {sorted(s.needs) or '[]'}"
                )
            elif c.group in inst.groups and not inst.candidate_rooms(c, s):
                errs.append(
                    f"{c.uid} section {s.index}: no room is a {s.room_kind} with "
                    f">= {inst.seats_for(c, s)} seats and facilities "
                    f"{sorted(s.needs) or '[]'}"
                )

        for day, p in c.pins:
            if (day, p) in inst.blocked_slots:
                errs.append(f"{c.uid}: pinned to {day} P{p}, which is college-wide blocked")
            if (day, p) in c.forbidden:
                errs.append(f"{c.uid}: {day} P{p} is both pinned and forbidden")
        if len(c.pins) > c.hours:
            errs.append(f"{c.uid}: {len(c.pins)} pins but only {c.hours}h")
        if c.max_per_day < 1:
            errs.append(f"{c.uid}: max_per_day must be >= 1")
        if c.students < 0:
            errs.append(f"{c.uid}: students must be >= 0")

    # Elective baskets must agree on hours and kind, or they cannot share slots.
    for gid in inst.groups:
        for bname, members in inst.baskets(gid).items():
            hours = {m.hours for m in members}
            kinds = {m.kind for m in members}
            if len(hours) > 1:
                errs.append(f"basket {bname!r} in {gid}: members disagree on hours {hours}")
            if len(kinds) > 1:
                errs.append(f"basket {bname!r} in {gid}: members disagree on kind {kinds}")

    if errs:
        raise InstanceError("instance is invalid:\n  - " + "\n  - ".join(errs))
