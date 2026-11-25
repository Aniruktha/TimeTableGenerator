"""The CP-SAT model.

Naming convention for decision variables:

    x[course, day, period]              course occupies this slot for its class
    blk[lab, day, block]                lab runs in this 2-period block
    y[course, section, day, period, room]   this section is in this room
    busy[group, day, period]            the class has *something* on
    sbusy[staff, day, period]           the staff member is teaching

Everything else is derived.  The hard constraints are all posted in
`_hard_*` methods and the soft ones accumulate penalty terms in `self._pen`,
so you can read off which is which.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import TYPE_CHECKING

from ortools.sat.python import cp_model

from .data import Course, Instance, Section
from .types import Meeting, Solution

if TYPE_CHECKING:
    from .baseline import Entry


class TimetableModel:
    """The CP-SAT model for one instance.

    ``baseline`` is a previous timetable to stay close to (see `baseline.py`);
    its ``locked`` rows become hard rules.  ``diagnose`` builds the hard
    constraints only, with each *relaxable* rule (a teacher's unavailability,
    a daily cap, a lock, a home room ...) switchable by an assumption literal,
    so that an infeasible instance can be explained by the rules that clash.
    """

    def __init__(
        self,
        inst: Instance,
        baseline: "list[Entry] | None" = None,
        diagnose: bool = False,
    ) -> None:
        self.inst = inst
        self.grid = inst.grid
        self.m = cp_model.CpModel()
        self.baseline = list(baseline or [])
        self.diagnose = diagnose
        # key -> (assumption literal, plain-English description)
        self._guards: dict[str, tuple[cp_model.IntVar, str]] = {}

        self.x: dict[tuple[str, str, int], cp_model.IntVar] = {}
        self.blk: dict[tuple[str, str, int], cp_model.IntVar] = {}
        self.y: dict[tuple[str, int, str, int, str], cp_model.IntVar] = {}
        self.busy: dict[tuple[str, str, int], cp_model.IntVar] = {}
        self.sbusy: dict[tuple[str, str, int], cp_model.IntVar] = {}

        self._pen: dict[str, list] = defaultdict(list)   # name -> [linear terms]
        self._pen_expr: dict[str, cp_model.LinearExpr] = {}

        self._by_uid = {c.uid: c for c in inst.courses}

        self._build()

    # ------------------------------------------------------------------ #
    # Model construction
    # ------------------------------------------------------------------ #

    # -- relaxable rules (only switchable in diagnose mode) ---------------- #

    def _guard(self, key: str, text: str):
        """The assumption literal for a relaxable rule, or None when solving."""
        if not self.diagnose:
            return None
        if key not in self._guards:
            self._guards[key] = (self.m.NewBoolVar(f"guard[{key}]"), text)
        return self._guards[key][0]

    def _add(self, ct, key: str | None = None, text: str = ""):
        """Post a constraint, enforced by a guard literal when diagnosing."""
        if key is not None:
            lit = self._guard(key, text)
            if lit is not None:
                ct.OnlyEnforceIf(lit)
        return ct

    def _rooms(self, c: Course, s: Section) -> list[str]:
        """Rooms a section may use.  When diagnosing, the home-room rule is a
        separate guarded constraint instead of a filter, so it can be blamed."""
        if self.diagnose and self.inst.home_room_of(c, s):
            seats = self.inst.seats_for(c, s)
            return [
                r.id for r in self.inst.rooms.values()
                if r.suits(s.room_kind, seats, s.needs)
            ]
        return self.inst.candidate_rooms(c, s)

    def _cname(self, c: Course) -> str:
        title = "" if c.title == c.code else f" {c.title.title()}"
        return f"{c.code}{title} ({self.inst.groups[c.group].name})"

    def _build(self) -> None:
        self._make_vars()
        self._hard_hours_and_shape()
        self._hard_group_clash()
        self._hard_baskets()
        self._hard_availability()
        self._hard_staff_clash()
        self._hard_rooms()
        self._baseline()
        if self.diagnose:
            return
        self._soft_student_gaps()
        self._soft_staff_gaps_and_days()
        self._soft_late_periods()
        self._soft_adjacent_days()
        self._soft_room_churn()
        self._soft_lab_spacing()
        self._objective()

    def _make_vars(self) -> None:
        m, grid = self.m, self.grid
        for c in self.inst.courses:
            for d, p in grid.slots():
                self.x[c.uid, d, p] = m.NewBoolVar(f"x[{c.uid},{d},P{p}]")
            if c.is_lab:
                for d in grid.days:
                    for k in range(len(grid.blocks)):
                        self.blk[c.uid, d, k] = m.NewBoolVar(f"blk[{c.uid},{d},B{k}]")
            for s in c.sections:
                for r in self._rooms(c, s):
                    for d, p in grid.slots():
                        self.y[c.uid, s.index, d, p, r] = m.NewBoolVar(
                            f"y[{c.uid},s{s.index},{d},P{p},{r}]"
                        )

        for gid in self.inst.groups:
            for d, p in grid.slots():
                self.busy[gid, d, p] = m.NewBoolVar(f"busy[{gid},{d},P{p}]")
        for sid in self.inst.staff:
            for d, p in grid.slots():
                self.sbusy[sid, d, p] = m.NewBoolVar(f"sbusy[{sid},{d},P{p}]")

    # -- H1/H7-H11: weekly hours and the shape of a course's meetings ------- #

    def _hard_hours_and_shape(self) -> None:
        m, grid = self.m, self.grid
        for c in self.inst.courses:
            cells = [self.x[c.uid, d, p] for d, p in grid.slots()]
            m.Add(sum(cells) == c.hours)                       # H1

            if c.is_lab:
                # H7: a lab lives inside one legal block, never across a break.
                in_block = {p for pair in grid.blocks for p in pair}
                for d in grid.days:
                    for p in grid.periods:
                        if p not in in_block:
                            m.Add(self.x[c.uid, d, p] == 0)
                    for k, (p1, p2) in enumerate(grid.blocks):
                        b = self.blk[c.uid, d, k]
                        m.Add(self.x[c.uid, d, p1] == b)
                        m.Add(self.x[c.uid, d, p2] == b)
                    # H9: at most one session of this lab per day
                    self._add(
                        m.Add(sum(self.blk[c.uid, d, k] for k in range(len(grid.blocks))) <= 1),
                        f"labdays:{c.uid}",
                        f"{self._cname(c)} holding its lab sessions on different days",
                    )
                # H8: exactly hours/2 two-period sessions
                m.Add(
                    sum(
                        self.blk[c.uid, d, k]
                        for d in grid.days
                        for k in range(len(grid.blocks))
                    )
                    == c.hours // 2
                )
            else:
                # H10: a theory course meets at most `max_per_day` times a day,
                # which spreads a 5-hour subject across the whole week.
                for d in grid.days:
                    self._add(
                        m.Add(sum(self.x[c.uid, d, p] for p in grid.periods) <= c.max_per_day),
                        f"spread:{c.uid}",
                        f"{self._cname(c)} meeting at most {c.max_per_day} time(s) a day",
                    )
                    if c.consecutive and c.max_per_day > 1:
                        # A day's meetings form one unbroken run: never a
                        # meeting, a hole, then the same subject again.
                        ps = grid.periods
                        for i, p in enumerate(ps):
                            for j in range(i + 2, len(ps)):
                                for r in ps[i + 1 : j]:
                                    m.Add(
                                        self.x[c.uid, d, p] + self.x[c.uid, d, ps[j]]
                                        - self.x[c.uid, d, r] <= 1
                                    )

            # H11: pinned slots
            for d, p in c.pins:
                self._add(
                    m.Add(self.x[c.uid, d, p] == 1),
                    f"pin:{c.uid}",
                    f"{self._cname(c)} pinned to "
                    + ", ".join(f"{a} P{b}" for a, b in c.pins),
                )

    # -- H2: a class is in at most one place at a time --------------------- #

    def _hard_group_clash(self) -> None:
        m = self.m
        for gid in self.inst.groups:
            units = self.inst.occupancy_units(gid)
            for d, p in self.grid.slots():
                # An elective basket counts once: its members run in parallel.
                m.Add(
                    sum(self.x[u[0].uid, d, p] for u in units) == self.busy[gid, d, p]
                )
            # H20: at most `max_free_per_week` free periods a week.  Fixed by
            # the hours (preflight refuses a setup over it), so this only
            # matters for explaining an infeasible result.
            cap = self.inst.max_free_per_week
            if cap is not None:
                open_slots = [sl for sl in self.grid.slots() if sl not in self.inst.blocked_slots]
                self._add(
                    m.Add(sum(self.busy[gid, d, p] for d, p in open_slots)
                          >= len(open_slots) - cap),
                    f"freecap:{gid}",
                    f"{self.inst.groups[gid].name} may have at most {cap} free periods a week",
                )

    # -- H3: elective baskets are locked to identical slots ---------------- #

    def _hard_baskets(self) -> None:
        m = self.m
        for gid in self.inst.groups:
            for members in self.inst.baskets(gid).values():
                head, *rest = members
                for other in rest:
                    for d, p in self.grid.slots():
                        m.Add(self.x[other.uid, d, p] == self.x[head.uid, d, p])

    # -- H12/H16: availability windows and college-wide holds -------------- #

    def _hard_availability(self) -> None:
        m = self.m
        for c in self.inst.courses:
            # Each reason a slot is closed is its own rule, so a diagnosis can
            # say *which* one is in the way.
            for d, p in sorted(c.forbidden):
                self._add(m.Add(self.x[c.uid, d, p] == 0), f"forbid:{c.uid}",
                          f"{self._cname(c)} kept out of "
                          + ", ".join(f"{a} P{b}" for a, b in sorted(c.forbidden)))
            for d, p in sorted(self.inst.blocked_slots):
                self._add(m.Add(self.x[c.uid, d, p] == 0), "blocked",
                          "the college-wide blocked slots")
            for sid in sorted({sid for s in c.sections for sid in s.staff}):
                member = self.inst.staff[sid]
                for d, p in sorted(member.unavailable):
                    self._add(m.Add(self.x[c.uid, d, p] == 0), f"avail:{sid}",
                              f"{member.name} being unavailable at "
                              f"{_slots_text(self.grid, member.unavailable)}")
                # H19: a teacher shared with another department is already
                # teaching there in these periods.
                taken = self.inst.taken_staff.get(sid, {})
                for d, p in sorted(taken):
                    self._add(m.Add(self.x[c.uid, d, p] == 0), f"taken:{sid}",
                              f"{member.name} already teaching in "
                              f"{_depts(taken)} at {_slots_text(self.grid, taken)}")

    # -- H4: no staff member is in two rooms at once ----------------------- #

    def _hard_staff_clash(self) -> None:
        m = self.m
        # One entry per *section* the person staffs, not per course: the
        # batches of a lab run simultaneously, so someone listed on two of
        # them would be in two rooms at once and must count twice.
        teaches: dict[str, list[str]] = defaultdict(list)
        for c in self.inst.courses:
            for s in c.sections:
                for sid in s.staff:
                    teaches[sid].append(c.uid)

        for sid in self.inst.staff:
            uids = teaches.get(sid, [])
            for d, p in self.grid.slots():
                if not uids:
                    m.Add(self.sbusy[sid, d, p] == 0)
                    continue
                # Forcing the sum into a Bool is what makes this a clash
                # constraint: two sections at once would need sbusy == 2.
                m.Add(sum(self.x[u, d, p] for u in uids) == self.sbusy[sid, d, p])

            member = self.inst.staff[sid]
            cap = member.max_periods_per_day
            # Periods they already teach in other departments use up the
            # same daily cap and the same runs as periods here.
            away = set(self.inst.taken_staff.get(sid, {}))
            for d in self.grid.days:
                there = sum(1 for p in self.grid.periods if (d, p) in away)
                self._add(
                    m.Add(sum(self.sbusy[sid, d, p] for p in self.grid.periods) <= cap - there),
                    f"cap:{sid}", f"{member.name} teaching at most {cap} periods a day"
                    + (" (counting other departments)" if away else ""),
                )

            # H17: no more than `max_consecutive` periods in an unbroken run.
            run = member.max_consecutive
            ps = self.grid.periods
            if run and uids and run < len(ps):
                for d in self.grid.days:
                    for i in range(len(ps) - run):
                        window = ps[i : i + run + 1]
                        there = sum(1 for q in window if (d, q) in away)
                        self._add(
                            m.Add(sum(self.sbusy[sid, d, q] for q in window) <= run - there),
                            f"run:{sid}",
                            f"{member.name} teaching at most {run} periods in a row",
                        )

    # -- H5/H6/H15: rooms ------------------------------------------------- #

    def _hard_rooms(self) -> None:
        m, grid = self.m, self.grid
        occupants: dict[tuple[str, str, int], list] = defaultdict(list)

        for c in self.inst.courses:
            for s in c.sections:
                rooms = self._rooms(c, s)                 # H6: already filtered
                home = self.inst.home_room_of(c, s) if self.diagnose else None
                if home:
                    grp = self.inst.groups[c.group]
                    for d, p in grid.slots():
                        for r in rooms:
                            if r != home:
                                self._add(
                                    m.Add(self.y[c.uid, s.index, d, p, r] == 0),
                                    f"home:{c.group}",
                                    f"{grp.name} having every class in its home room {home}",
                                )
                # H19: a room shared with another department is in use there.
                for r in rooms:
                    taken = self.inst.taken_rooms.get(r, {})
                    for d, p in sorted(taken):
                        self._add(m.Add(self.y[c.uid, s.index, d, p, r] == 0),
                                  f"takenroom:{r}",
                                  f"room {r} already in use by {_depts(taken)} at "
                                  f"{_slots_text(grid, taken)}")
                for d, p in grid.slots():
                    picks = [self.y[c.uid, s.index, d, p, r] for r in rooms]
                    # Every parallel section needs its own room whenever the
                    # course meets -- this is H15, batch/room feasibility.
                    m.Add(sum(picks) == self.x[c.uid, d, p])
                    for r, var in zip(rooms, picks):
                        occupants[r, d, p].append(var)
                if c.is_lab:
                    # A lab keeps the same room across both halves of its block.
                    for d in grid.days:
                        for p1, p2 in grid.blocks:
                            for r in rooms:
                                m.Add(
                                    self.y[c.uid, s.index, d, p1, r]
                                    == self.y[c.uid, s.index, d, p2, r]
                                )

        for key, vars_ in occupants.items():          # H5
            if len(vars_) > 1:
                m.AddAtMostOne(vars_)

    # ------------------------------------------------------------------ #
    # Soft constraints
    # ------------------------------------------------------------------ #

    # Every penalty variable below is pinned in both directions, never just
    # bounded from below.  The objective would push a one-sided variable down
    # anyway, but only while its weight is non-zero; exact definitions keep
    # the reported counts true for every weight, including 0.

    def _gap_vars(self, tag: str, occupied: dict[tuple[str, int], cp_model.IntVar]):
        """Count free periods that have a class both before and after them.

        A hole in the middle of the day is the thing everyone actually
        complains about; a free last period is a gift, not a gap.  This only
        moves free periods to the ends of days -- how many there are is the
        weekly arithmetic of slots minus teaching.
        """
        m, grid = self.m, self.grid
        gaps = []
        for d in grid.days:
            started, ending = {}, {}
            for i, p in enumerate(grid.periods):
                s = m.NewBoolVar(f"started[{tag},{d},P{p}]")
                m.AddMaxEquality(s, [occupied[d, q] for q in grid.periods[: i + 1]])
                started[p] = s
                e = m.NewBoolVar(f"ending[{tag},{d},P{p}]")
                m.AddMaxEquality(e, [occupied[d, q] for q in grid.periods[i:]])
                ending[p] = e
            for p in grid.periods:
                g = m.NewBoolVar(f"gap[{tag},{d},P{p}]")
                # g == started AND ending AND NOT occupied: an enclosed hole.
                m.AddBoolAnd(
                    [started[p], ending[p], occupied[d, p].Not()]
                ).OnlyEnforceIf(g)
                m.AddBoolOr(
                    [started[p].Not(), ending[p].Not(), occupied[d, p]]
                ).OnlyEnforceIf(g.Not())
                gaps.append(g)
        return gaps

    def _soft_student_gaps(self) -> None:                      # S1
        for gid in self.inst.groups:
            occ = {(d, p): self.busy[gid, d, p] for d, p in self.grid.slots()}
            self._pen["student_gap"] += self._gap_vars(f"g:{gid}", occ)

    def _soft_staff_gaps_and_days(self) -> None:               # S6, S8
        m, grid = self.m, self.grid
        for sid, member in self.inst.staff.items():
            if not self.inst.courses_of_staff(sid):
                continue
            occ = {(d, p): self.sbusy[sid, d, p] for d, p in grid.slots()}
            self._pen["staff_gap"] += self._gap_vars(f"t:{sid}", occ)

            # Visiting and other-department staff travel in; every extra day on
            # campus is a real cost to them, so weight theirs harder.
            factor = 3 if member.prefer_few_days else 1
            for d in grid.days:
                on = m.NewBoolVar(f"onsite[{sid},{d}]")
                m.AddMaxEquality(on, [self.sbusy[sid, d, p] for p in grid.periods])
                self._pen["staff_days"] += [on] * factor

    def _soft_late_periods(self) -> None:                      # S5
        grid = self.grid
        if len(grid.periods) < 2:
            return
        last, second_last = grid.periods[-1], grid.periods[-2]
        for c in self.inst.courses:
            if c.kind != "theory":
                continue
            for d in grid.days:
                self._pen["late_period"] += [self.x[c.uid, d, last]] * 2
                self._pen["late_period"] += [self.x[c.uid, d, second_last]]

    def _soft_adjacent_days(self) -> None:                     # S2
        m, grid = self.m, self.grid
        n_days = len(grid.days)
        for c in self.inst.courses:
            # A course meeting on (almost) every day has no spread to gain.
            if c.is_lab or c.hours >= n_days:
                continue
            meets = {}
            for d in grid.days:
                v = m.NewBoolVar(f"meets[{c.uid},{d}]")
                m.AddMaxEquality(v, [self.x[c.uid, d, p] for p in grid.periods])
                meets[d] = v
            for a, b in zip(grid.days, grid.days[1:]):
                adj = m.NewBoolVar(f"adj[{c.uid},{a}-{b}]")
                m.AddMinEquality(adj, [meets[a], meets[b]])   # both days
                self._pen["adjacent_days"].append(adj)

    def _soft_room_churn(self) -> None:                        # S10
        m, grid = self.m, self.grid
        for c in self.inst.courses:
            for s in c.sections:
                for r in self._rooms(c, s):
                    used = m.NewBoolVar(f"used[{c.uid},s{s.index},{r}]")
                    m.AddMaxEquality(
                        used, [self.y[c.uid, s.index, d, p, r] for d, p in grid.slots()]
                    )
                    self._pen["room_churn"].append(used)

    def _soft_lab_spacing(self) -> None:                       # S13, S4
        m, grid = self.m, self.grid
        n_blocks = len(grid.blocks)
        for gid in self.inst.groups:
            labs = [c for c in self.inst.courses_of(gid) if c.is_lab]
            if not labs:
                continue
            for d in grid.days:
                same_day = [
                    self.blk[c.uid, d, k] for c in labs for k in range(n_blocks)
                ]
                # extra == max(0, labs that day - 1)
                n = m.NewIntVar(0, len(same_day), f"labsday[{gid},{d}]")
                m.Add(n == sum(same_day))
                extra = m.NewIntVar(0, len(same_day), f"extralabs[{gid},{d}]")
                m.AddMaxEquality(extra, [0, n - 1])
                self._pen["two_labs_per_day"].append(extra)

        if self.inst.weights.early_lab:
            for c in self.inst.courses:
                if not c.is_lab:
                    continue
                for d in grid.days:
                    for k in range(n_blocks):
                        self._pen["early_lab"] += [self.blk[c.uid, d, k]] * k

    # -- the published timetable: stay close, honour locks ----------------- #

    def _baseline(self) -> None:
        if not self.baseline:
            return
        from .baseline import split        # baseline imports Meeting from here

        m = self.m
        usable, _dropped = split(self.inst, self.baseline)
        courses = self._by_uid
        kept_slots: set[tuple[str, str, int]] = set()
        kept_rooms: set[tuple[str, int, str, int, str]] = set()
        for e in usable:
            c = courses[e.uid]
            x = self.x[e.uid, e.day, e.period]
            if e.slot_key not in kept_slots:
                kept_slots.add(e.slot_key)
                if not self.diagnose:
                    self._pen["changed_slot"].append(1 - x)
            yv = self.y.get((e.uid, e.section, e.day, e.period, e.room))
            if yv is not None:
                kept_rooms.add((e.uid, e.section, e.day, e.period, e.room))
                if not self.diagnose:
                    self._pen["changed_room"].append(x - yv)
            if e.locked:
                key = f"lock:{e.uid}:{e.day}:{e.period}"
                text = f"{self._cname(c)} locked at {e.day} P{e.period}"
                self._add(m.Add(x == 1), key, text)
                if yv is not None:
                    self._add(m.Add(yv == 1), key, text)

        # Start the search from the published timetable: it is usually all
        # but legal already, so this finds a near-identical answer fast.
        for (uid, d, p), var in self.x.items():
            m.AddHint(var, (uid, d, p) in kept_slots)
        for key, var in self.y.items():
            if key in kept_rooms:
                m.AddHint(var, 1)

    # ------------------------------------------------------------------ #

    def _objective(self) -> None:
        m = self.m
        w = self.inst.weights
        terms = []
        for name, vars_ in self._pen.items():
            weight = getattr(w, name, 0)
            if not vars_:
                continue
            # A plain expression, not a bounded IntVar: a guessed upper bound
            # on the total could silently make a legal timetable infeasible.
            total = sum(vars_)
            self._pen_expr[name] = total
            if weight:
                terms.append(weight * total)
        if terms:
            m.Minimize(sum(terms))

    # ------------------------------------------------------------------ #
    # Solving
    # ------------------------------------------------------------------ #

    def solve(
        self,
        time_limit: float = 60.0,
        workers: int = 8,
        log: bool = False,
        seed: int = 0,
        stop: threading.Event | None = None,
    ) -> Solution:
        """Search for up to `time_limit` seconds.

        Setting `stop` (from another thread) ends the search early; the best
        timetable found by then, if any, is returned as usual.
        """
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = time_limit
        solver.parameters.num_workers = workers
        solver.parameters.log_search_progress = log
        solver.parameters.random_seed = seed
        finished = threading.Event()
        if stop is not None:
            def watch() -> None:
                # Keep asking until the search has ended: a stop that arrives
                # before CP-SAT has started searching would otherwise be lost.
                while not finished.is_set():
                    if stop.wait(0.2):
                        solver.stop_search()
                        finished.wait(0.2)
            threading.Thread(target=watch, daemon=True).start()
        started = time.monotonic()
        try:
            status = solver.Solve(self.m)
        finally:
            finished.set()
        elapsed = time.monotonic() - started

        name = solver.StatusName(status)
        sol = Solution(status=name, wall_time=elapsed)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return sol

        sol.objective = int(solver.ObjectiveValue()) if self._pen_expr else 0
        sol.best_bound = int(solver.BestObjectiveBound()) if self._pen_expr else 0
        sol.penalties = {n: int(solver.Value(v)) for n, v in self._pen_expr.items()}

        for c in self.inst.courses:
            for s in c.sections:
                for d, p in self.grid.slots():
                    if not solver.Value(self.x[c.uid, d, p]):
                        continue
                    room = next(
                        (
                            r
                            for r in self.inst.candidate_rooms(c, s)
                            if solver.Value(self.y[c.uid, s.index, d, p, r])
                        ),
                        "?",
                    )
                    sol.meetings.append(
                        Meeting(
                            group=c.group,
                            course=c.code,
                            title=c.title,
                            kind=c.kind,
                            day=d,
                            period=p,
                            section=s.index,
                            staff=s.staff,
                            room=room,
                        )
                    )
        return sol


def solve(inst: Instance, baseline=None, **kw) -> Solution:
    return TimetableModel(inst, baseline=baseline).solve(**kw)


def explain(inst: Instance, baseline=None, time_limit: float = 30.0) -> list[str] | None:
    """Why no timetable exists: a small set of rules that cannot all hold.

    Every relaxable rule is switched on by an assumption; when the hard model
    is infeasible CP-SAT reports a subset of those assumptions that is already
    contradictory.  Returns their descriptions (empty means the clash is in
    the fixed structure -- hours, rooms, batches -- rather than any one rule),
    or None if the search could not decide in time.
    """
    tm = TimetableModel(inst, baseline=baseline, diagnose=True)
    lits = {lit.Index(): text for lit, text in tm._guards.values()}
    tm.m.AddAssumptions([lit for lit, _ in tm._guards.values()])
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    # Core extraction is only reliable on a single search worker.
    solver.parameters.num_workers = 1
    status = solver.Solve(tm.m)
    if status != cp_model.INFEASIBLE:
        return None
    core = solver.SufficientAssumptionsForInfeasibility()
    return sorted({lits[i] for i in core if i in lits})


def _depts(taken) -> str:
    return ", ".join(sorted({t.department for t in taken.values()}))


def _slots_text(grid, slots) -> str:
    """{(MON,1)..(MON,8),(FRI,5)} -> "all of MON, FRI P5"."""
    by_day: dict[str, list[int]] = defaultdict(list)
    for d, p in slots:
        by_day[d].append(p)
    parts = []
    for d in grid.days:
        ps = sorted(by_day.get(d, []))
        if not ps:
            continue
        if ps == list(grid.periods):
            parts.append(f"all of {d}")
        elif ps == list(range(ps[0], ps[-1] + 1)) and len(ps) > 1:
            parts.append(f"{d} P{ps[0]}-{ps[-1]}")
        else:
            parts.append(f"{d} " + ",".join(f"P{p}" for p in ps))
    return ", ".join(parts)
