# Timetable

A college timetable generator with a sign-in portal. The timetable office
builds the week in the browser, a CP-SAT solver works out a clash-free
timetable, an independent checker re-verifies every rule, and once it is
published every **teacher** and **student** signs in and sees their own week.

Built for the AMCS department at PSG College of Technology, Coimbatore. The
rules are general: any department that has rooms, teachers, classes, subjects
and two-period labs fits.

**Version 1.0.0.** See [CHANGELOG.md](CHANGELOG.md).

| Who | Signs in to | Can |
| --- | --- | --- |
| Administrator | **Build · Published · People** | enter data, generate, publish, roll back, manage logins |
| Teacher | **My timetable** | see every period they take: class, room, today first; print it |
| Student | **My timetable** | see their class's week, subjects and faculty; print it |

## Quick start

```bash
uv sync
uv run tt web                          # http://127.0.0.1:8000
```

The first visit asks you to create the administrator account. Then:

1. **Build**: load an example or enter your rooms, teachers, classes and
   subjects, then press **Generate**.
2. Check the result and press **Publish**.
3. **People → Add every teacher** creates a login for each teacher in the
   live timetable. **Import students (CSV)** takes `roll_no, name, class`.
   Hand out the temporary passwords; everyone picks their own the first time
   they sign in.

To put it on a server for the whole college, see
[docs/DEPLOY.md](docs/DEPLOY.md) (Docker, HTTPS, backups). How each role uses
it is in [docs/USER_GUIDE.md](docs/USER_GUIDE.md).

Or from the terminal:

```bash
uv run tt --data data/tiny_demo.yaml solve      # small demo, solves in under a second
uv run tt check                        # validate the instance, look for impossibilities
uv run tt workload                     # per-staff load: where infeasibility comes from
uv run tt solve --time 120 --rooms     # generate, verify, print, export
uv run tt user list                    # sign-in accounts (also: user add, user passwd)
uv run tt backup                       # copy the site database safely while it runs
```

---

## Running it

**Input** is your rooms, teachers, classes and subjects. In the browser you
type them into a form, or import each kind from its own CSV; on the command
line they come from one YAML file. Two ready-made ones are bundled in `data/`:

| File | What it is |
| --- | --- |
| `data/tiny_demo.yaml` | One class, four courses, four staff. Solves optimally in ~0.2s. Start here. |
| `data/amcs_sem2.yaml` | The real slice — four M.Sc. branches, 40 courses, 27 staff. Needs 60–120s. |
| `data/demo_*.yaml` | Six **invented** departments (CSE, IT, ECE, EEE, MECH, CIVIL), four classes each, sharing a Science & Humanities teaching pool and the physics and chemistry labs. Not real people or timetables. |

### A whole demo college in one command

```bash
TTGEN_HOME=/tmp/tt-demo uv run tt demo        # about 4 minutes
TTGEN_HOME=/tmp/tt-demo uv run tt web
```

`tt demo` fills an **empty** site with seven departments: the real AMCS slice
plus the six invented ones. It adds the departments, the college lists of
teachers and rooms, a college-wide hold, a generated and published timetable
for each department (each fitted around the ones before it), and about 200
logins: a college administrator (`principal`), one office account per
department (`cse.office`, ...), every teacher, and three students per class.
Every login shares one password, which the command prints; the full list is
written to `state/demo-logins.csv`. It refuses to run on a site that already
has accounts, and must never be used on a site real students use.

`tt demo --only AMCS CSE` loads just those; `--time` sets the seconds per
department; `--password` chooses the shared password.

**Output** is a timetable in three views (per class, per staff member, per
room) plus two exports:

- `timetable.html` — print-ready, one timetable per sheet (A4 landscape): every
  class with the subject / faculty / room list under its grid, every teacher's
  week, every room's week, and a teacher-workload summary. Print it, or use the
  browser's *Save as PDF*.
- `timetable.csv` — one row per scheduled meeting, with a `locked` column. Keep
  it: it is the file you re-plan from later (see below).

### In the browser

`uv run tt web`, sign in as an administrator, open **Build**. Six steps, one thing at a time: **Start → Rooms → Teachers → Classes →
Subjects → Generate**. Each step has its own small form — add a row, edit it,
delete it — and its own CSV importer, so a spreadsheet of rooms and a
spreadsheet of subjects go in separately rather than as one large file. Every
importer offers a blank template with the right column headings, and reports
per-row what it accepted and what it refused, with the reason.

The first step is a **library**, so nothing lives only in your Downloads
folder. It lists the bundled examples from `data/*.yaml` and, below them, your
department's own setups. **Save to this site** stores the current one in the
site database and it appears in the list straight away; **Open** brings it
back, **Delete** removes it. Saving under a name your department already used
updates that entry, unless someone else changed it since you opened it.

Drop any `.yaml` into `data/` itself to have it listed as a bundled
example instead. **Download as file** and **Open a file** still move setups on
and off the machine, and it is all the same YAML the CLI reads.

Before generating, **Check for problems** looks for anything arithmetically
impossible (a teacher assigned more hours than they have free slots, a class
needing more periods than the week holds) and says which one to change. After
generating you get **class timetables**, **teacher timetables**, **room
usage**, a plain-English **quality** breakdown, and a **preview** of the exact
file the download button produces.

Error messages are rewritten into something actionable — "PART needs a lab
holding at least 40 students, and you don't have one. Add a bigger lab, or
split the subject into batches" rather than the solver's own wording.

The solver runs on your own server. Nothing is sent anywhere else.

### In the terminal

`tt solve` prints the grids and writes `out/timetable.csv` and
`out/timetable.html` (change the directory with `--out`). Point any command at
a different instance with `--data`:

```bash
uv run tt --data path/to/mine.yaml solve --time 120 --rooms
```

Useful flags: `--time` (search budget in seconds), `--seed` (a different seed
gives a different timetable of similar quality), `--staff` (staff names inside
the class grids), `--staff-grids`, `--rooms`, `--log`, and `--baseline` (below).

`tt web --port 8001` picks another port; if the port is taken it says so
instead of crashing.

## Re-planning a published timetable

Once a timetable is out, a change in week six must not hand everyone a new
week. Give the solver the timetable you published and it moves only what the
change forces:

```bash
uv run tt solve --baseline out/timetable.csv     # the CSV you published
```

- Every published period that moves costs `changed_slot` (100) and every kept
  period that changes room costs `changed_room` (10) — both outweigh every
  comfort preference, so nothing moves for the sake of tidiness.
- Rows with `locked` = `yes` are **hard**: that subject stays in that slot (and
  room). Mark them in the CSV, or click a period in the browser and choose
  *Lock here*.
- The run ends with what changed: periods moved (old → new), rooms changed,
  classes affected and the teachers to tell.
- Locks that can no longer hold (the teacher is now away, the slot is now
  blocked, two locks collide) are refused before solving, with the reason.
  Rows that no longer match the data (a deleted subject) are listed and skipped.

On the AMCS instance, giving JANANI K a new Monday-morning commitment moves
**4 of 133** class-periods (her two Monday labs) and nothing else, in about 5
seconds. Without a baseline the same re-solve reshuffles most of the week.

In the browser it is one flow: generate, then click any period to **lock** it
or **move it elsewhere** (that adds a "not here" rule to the subject), and press
**Re-plan now**. Changed periods are outlined. The latest timetable travels
inside the setup, so *Save to this site* keeps it, and a re-plan weeks later
starts from it; *Load a published timetable (CSV)* on the Generate step does
the same from a file. *Try a different one* makes a fresh timetable that still
honours the locks.

## When no timetable exists

`tt check` catches the arithmetic impossibilities up front. When the data
passes those but the solver still proves there is no timetable, it now says
which rules clash instead of just "infeasible": every relaxable rule (a
teacher's unavailability, daily cap or run limit, a subject's once-a-day
spread, a pin, a lock, a home room, lab sessions on different days) gets an
assumption literal, and CP-SAT returns a set of them that cannot all hold:

```
No timetable exists.  These rules cannot all hold together -- relax at least one:
  x ABILASHA P B being unavailable at all of MON, all of TUE, all of WED
  x ABILASHA P B teaching at most 4 periods a day
  x 23XC26 Data Structures Laboratory (...) holding its lab sessions on different days
  ...
```

## Free periods

The number of free periods a class gets in a week is not a scheduling
decision — it is subtraction:

```
free periods = (days x periods per day) - periods of teaching
```

For the shipped AMCS instance that is `40 - 33 = 7` per class, and no
arrangement of the timetable changes it.

**Free periods are a weekly quantity, never a daily one.** The solver places
each class's teaching hours and every slot left over is free. There is no
per-day minimum or maximum for a class, so a full Monday and a light Friday
are both legal. The only thing that steers *where* the free periods land is
S1: a free period stranded in the middle of a day is penalised heavily, so
they collect at the start or end of days instead.

### A weekly limit

`max_free_per_week: 2` at the top of a setup (the Start step's **Most free
periods a class may have in a week**; new setups in the browser start at 2)
caps every class's free periods. Every period a class is not taught counts,
first and last periods of a day included; college-wide holds do not. Because
the count is subtraction, a class over the limit is refused before solving
with the number of periods to add -- e.g. the shipped AMCS week needs 4-5 more
per class, or the 7-period day below. The verifier re-counts it (H20). A setup
without the field has no limit.

The old per-day class settings (`min_periods_per_day`, `max_periods_per_day`
and `free_policy` on a class, and the `load_imbalance` / `free_bunching`
weights) are refused on load with a message saying to delete them — they are
not silently ignored. Staff keep their own `max_periods_per_day` (H14).

### Getting the weekly total down

Since the total is arithmetic, only two things move it: teach more hours, or
make the week smaller. For AMCS, dropping the 8th period is decisive:

| Week | Free periods per class |
| --- | --- |
| 8 periods x 5 days (as shipped) | 7, 7, 6, 7 |
| **7 periods x 5 days** | **2, 2, 1, 2** |

Seven periods is the shortest day that still fits 33–34 hours across five
days, so 1–2 free periods a week is the floor without cutting subject hours.
The browser works this out for you and says so on the Classes step.

### Why the solver runs server-side

CP-SAT is a native library, so the browser cannot run it. The page posts the
instance to a small FastAPI app (`src/ttgen/web.py`), which builds and searches
the model, runs the same independent verifier the CLI runs, and returns the
meeting list as JSON. The exports come from the identical `report` functions
the CLI calls, so the terminal and the browser can never disagree.

---

## Why start here

The current slice is **all four M.Sc. branches at Semester 2** — Software
Systems, Cyber Security, Data Science and Theoretical Computer Science —
sharing one faculty pool and one room pool.

That choice is the whole point. Scheduling *one* branch alone is trivial: with
33 hours in 40 slots and no external contention, almost any greedy assignment
works, and it would prove nothing. But at Semester 2 the four classes share **10
staff members** — `JANANI K` teaches labs in three branches, `UMA VETRI SELVI G`
carries 18 periods a week across three — so every solution has to resolve real
cross-branch conflicts. It is the smallest instance that still contains the
actual difficulty.

Numbers for the current instance: 4 classes, 40 courses, 27 staff, 16 rooms,
~19k boolean variables. A **15-second** run already returns a fully legal
timetable with zero mid-day idle periods for every class; longer runs trade the
remaining cost down (about 545 at 60s, with home rooms) without ever proving optimality, which does not
matter here — see the note on reading the summary table below.

### The staged plan

| Stage | Scope | New difficulty it introduces |
|---|---|---|
| **1 (built)** | 4 branches × Sem 2 | shared faculty, shared labs, batch splitting |
| 2 | 4 branches × Sems 2, 4, 6, 8 | 16 classes, ~4× the staff contention |
| 3 | + electives and open electives | baskets running in parallel (modelled, not yet in the data) |
| 4 | + BSc CS&D, MSc Applied Maths, Saturday project slots | the full department, cross-programme staff |

Everything after stage 1 is a data change, not a code change. The model already
handles elective baskets, blocked slots, visiting-faculty windows and per-course
day caps — stage 1 just does not exercise all of them.

---

## What the PDF told us

Three things worth knowing before you argue with the constraint list, all read
off `TT_even_25-26.pdf`:

**1. "At most 2 free periods a week" is a curriculum fact, not a scheduling
constraint.** Total free periods = 40 − (total taught hours), and taught hours
are fixed by the syllabus before the solver ever runs. The real Sem-2
timetables carry 33–34 hours, so **6–7 free periods per week is what the
department actually schedules today**, not 2. What you *can* control is *where*
the free periods land, which is why the model counts free periods per week and
only penalises mid-day holes. To hold every class to ≤2 free periods, set
`max_free_per_week: 2` and either give each class ~38 hours (library,
tutorial, mentoring) or drop to a 7-period day.

**2. Period 8 (16:20–17:10) is real but lightly used**, and the printed grid has
12 columns of which only 8 are ever used at these semesters. Sem-6 BSc uses
Saturday for project work.

**3. Rooms matter more than expected.** Every cell in the PDF carries a room
code, and those rooms span five buildings (`M`, `J`, `H`, `A`, `K`). Labs and
lecture halls are drawn from disjoint pools, and a three-batch lab such as
`23XC27` needs three free labs *simultaneously*.

---

## Hard constraints

These are inviolable. If they contradict each other the instance is infeasible,
and `tt check` tries to say why in words before the solver ever runs.

| # | Constraint | Where |
|---|---|---|
| H1 | Every course gets exactly its prescribed weekly hours | `model._hard_hours_and_shape` |
| H2 | A class is never in two places at once | `model._hard_group_clash` |
| H3 | Elective-basket members occupy identical slots (students split between them) | `model._hard_baskets` |
| H4 | A staff member is never double-booked — **across all branches and programmes**, and never on two parallel batches of one lab | `model._hard_staff_clash` |
| H5 | A room hosts at most one session per period | `model._hard_rooms` |
| H6 | Rooms must match kind, seat the class (or an elective's `students`), and have required facilities. A class with a `home_room` has all its whole-class theory and activity periods there; a subject with `room:` / `rooms:` uses only those | `data.Instance.candidate_rooms` |
| H7 | A lab occupies **one legal block** — `(1,2) (3,4) (5,6) (7,8)` — never across a break | `model._hard_hours_and_shape` |
| H8 | A 4-hour lab is exactly two 2-period sessions | same |
| H9 | Those sessions fall on different days | same |
| H10 | A theory course meets at most `max_per_day` times a day (default `ceil(hours / days)`: 1 for a 5-hour subject, 2 for a 6-hour one). With `consecutive: true` a day's meetings are adjacent periods | same |
| H11 | Pinned activities land where they are pinned (e.g. the common tutor-ward hour) | same |
| H12 | Staff unavailability windows are respected — visiting faculty, other-department commitments | `model._hard_availability` |
| H14 | No staff member exceeds `max_periods_per_day` | `model._hard_staff_clash` |
| H15 | Every parallel lab batch gets its own staff **and its own room**, simultaneously (the checker confirms the batches meet at the same times) | `model._hard_rooms` |
| H16 | College-wide blocked slots stay empty | `model._hard_availability` |
| H17 | No staff member teaches more than `max_consecutive` periods in a row (0 = no limit; short breaks don't reset the count) | `model._hard_staff_clash` |
| H18 | Locked periods of a baseline stay in their slot and room | `model._baseline` |
| H19 | A teacher or room shared with another department keeps clear of every period it has in that department's live timetable, matched by clock time. Its daily cap and longest run count those periods too | `elsewhere`, `model._hard_availability`, `model._hard_rooms` |
| H20 | A class has at most `max_free_per_week` free periods a week, when set | `preflight.check`, `model._hard_group_clash` |

There is no H13 any more: it bounded a class's periods per day, which is a
per-day free-period rule. Free periods are counted per week (see above).

**H7 is the one people get wrong.** "Two consecutive periods" is not enough —
periods 2 and 3 are consecutive but have a 20-minute break between them. The
grid declares which pairs are legal and the model only ever uses those.

## Soft constraints

Penalties in a weighted objective. Every weight lives in the YAML, so you can
retune priorities without touching code; set one to `0` to switch it off.

| # | Preference | Weight | Note |
|---|---|---|---|
| S1 | No idle period in the *middle* of a class's day | 40 | A free last period is a gift; a hole at 11:20 is not. This is why it dominates. |
| S2 | Spread a subject out — avoid back-to-back days | 2 | Skipped for courses meeting ~daily anyway |
| S5 | Keep theory out of the last periods | 3 | Last period weighted double |
| S6 | No idle period in the middle of a staff member's day | 8 | |
| S8 | Fewer days on campus per staff member | 5 | **Tripled for visiting/other-dept staff** — they travel in |
| S10 | A section should keep the same room all week | 1 | |
| S13 | Avoid two labs in one day for a class | 6 | |
| S4 | Prefer labs earlier in the day | 0 | Off by default; turn it on if the department wants it |
| R1 | A published period that had to move | 100 | Only with `--baseline` |
| R2 | A kept period that changed room | 10 | Only with `--baseline` |

### Rooms

Give each class its lecture hall and it stays there:

```yaml
groups:
  - {id: SS-S2, name: "M.Sc. Software Systems - Sem 2", strength: 40, home_room: M201}
courses:
  - {code: SMR, ..., room: SEMINAR_HALL}   # a subject that always meets in one place
```

Labs, electives (whose students split across parallel rooms) and subjects with
their own `room` are placed by their own rules. The bundled AMCS file assigns
M201/M202/M503/M504 as **placeholders** — set them to the rooms on the published
timetable. Staff take `max_consecutive: 3` the same way.

Weights are ordinal, not absolute: `student_gap: 40` against `late_period: 3`
says the solver should happily push a dozen classes into the last period to
close one hole in a student's day. Read the `tt solve` summary table by the
**Violations** column, not the total — the `staff_days` count has a large
irreducible floor (a 5-hour subject at one period a day *requires* five days),
so the total cost never approaches zero and the "lower bound" gap looks worse
than the timetable is.

---

## Design decisions worth knowing

**Staff assignment is input, not output.** The department decides who teaches
what, then asks for a timetable. The solver decides *when* and *where*, never
*who*. Folding teacher-assignment in would multiply the search space and solve a
problem nobody asked for.

**Batches are sections.** A lab with three staff is three parallel sections of
one course: one class-period consumed, three staff busy, three lab rooms taken.

**A verifier that did not build the model re-checks every hard constraint**
(`verify.py`). It re-derives each rule from the instance and the meeting list.
Nobody should trust a generated timetable that has only been checked by the code
that generated it — and `tt solve` exits non-zero if the verifier objects.

**Infeasibility is explained arithmetically, up front.** `preflight.py` runs
counting arguments before the solver — staff hours vs. reachable slots, lab
blocks vs. available blocks, pins that collide, courses whose staff blackouts
leave too few days. CP-SAT's `INFEASIBLE` is one word with no explanation;
these checks turn the common causes into a sentence you can act on.

**Different `--seed`, different timetable.** Useful for putting two or three
options in front of the department instead of one take-it-or-leave-it grid.

---

## Layout

```
data/amcs_sem2.yaml     the instance: real courses, staff and rooms from the PDF
data/tiny_demo.yaml     a one-class demo instance that solves instantly
src/ttgen/config.py     time grid (periods, breaks, legal lab blocks) + weights
src/ttgen/data.py       instance model, YAML loader, data validation
src/ttgen/preflight.py  counting arguments that prove infeasibility early
src/ttgen/model.py      the CP-SAT model — hard constraints, then soft
src/ttgen/baseline.py   published timetable as a baseline: load, locks, diff
src/ttgen/verify.py     independent re-check of a solution
src/ttgen/report.py     class / staff / room views, CSV + HTML export
src/ttgen/cli.py        tt check | workload | solve | web | serve | user | backup | demo
src/ttgen/demo.py       the invented demo departments, and `tt demo` to load a demo college
src/ttgen/web.py        FastAPI app: builder API, pages, request guards
src/ttgen/accounts.py   sign-in, sessions, roles, the accounts API
src/ttgen/publish.py    publishing versions; each person's slice of the live one
src/ttgen/jobs.py       the background queue that generating runs in
src/ttgen/college.py    checking a setup against the college list of teachers and rooms
src/ttgen/store.py      the SQLite database: accounts, publications, setups, drafts,
                        departments, college lists, activity; numbered migrations
src/ttgen/settings.py   deployment settings from the environment
src/ttgen/static/       login, portal, builder, people and published pages
docs/                   deployment guide, user guide
Dockerfile, compose.yaml  one-container deployment
tests/                  every hard constraint, plus sign-in / roles / publishing over HTTP
```

## Not modelled yet

Listed honestly, in the order they are likely to matter:

- **Building transitions.** The PDF shows classes moving between `M`, `J`, `H`,
  `A` and `K` blocks between consecutive periods. Penalising that needs a
  per-slot building variable; the hook is `_soft_lab_spacing`'s neighbourhood.
- **Consecutive-day room stickiness** beyond the current per-section count.
- **Saturday and evening periods** (9–12 in the printed grid), used for
  final-year project work.
- **Staff preference profiles** ("prefers mornings") — the mechanism exists as
  `unavailable`, but only as a hard block, not a soft preference.
- **Multi-week or alternating-week patterns.**
