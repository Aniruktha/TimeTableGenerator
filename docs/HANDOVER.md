# Handover: Timetable

Where the project stands, how it works, what is missing, and the safe way to
put it live. Written 2026-11-21, updated 2026-11-25. Keep it up to date as things change.

---

## 1. What it is, in one minute

A website for the college timetable office.

1. The office enters **rooms, teachers, classes and subjects** (Build page).
2. They press **Generate**. A solver (Google OR-Tools CP-SAT) searches for a
   week where nobody and nothing is in two places at once and every rule holds.
3. A **separate checker** (`verify.py`) re-checks the answer from scratch.
   A timetable that fails it can never be published.
4. They press **Publish**. Teachers and students sign in and see only their
   own week.

It is one Python program with one SQLite database file. It runs directly
(`tt serve`) or in Docker.

---

## 2. Where the code is

| PR | Branch | What it adds | State |
|---|---|---|---|
| #3 | `aniruktha/core-correctness` → `main` | Solver rules, home classrooms, re-planning, explanations | Open |
| #4 | `aniruktha/v1-product` → #3 | Sign-in, roles, publishing, portal, Docker, deploy guide | Open |
| #5 | `aniruktha/multi-department` → #4 | One live timetable per department, free-period limit, publish race fix | Open |
| — | `aniruktha/college-rollout`, off #5, **not committed or pushed** | Everything under "Unreleased: ready for a whole college" in CHANGELOG.md | Local working tree |

**Merge order: #3 → #4 → #5, then commit `aniruktha/college-rollout` and open
a PR for it.** Each PR's base switches to `main` when the one below it merges.
Then run `uv run pytest` on `main`: expect 151 passed.

---

## 3. Code map

| File | Job |
|---|---|
| `src/ttgen/data.py` | Reads a setup (YAML or the browser's JSON) into an `Instance`; rejects bad data with a clear message |
| `src/ttgen/config.py` | The day's periods, lab blocks, and the weights of the "nice to have" rules |
| `src/ttgen/preflight.py` | Arithmetic checks *before* solving ("this teacher has 42 hours but only 40 periods exist") |
| `src/ttgen/model.py` | The solver model: hard rules H1–H20 and soft rules S1–S13; `explain()` names conflicting rules when nothing fits |
| `src/ttgen/verify.py` | Independent re-check of every hard rule on a finished timetable |
| `src/ttgen/baseline.py` | Re-planning: stay close to a published timetable, keep locked periods |
| `src/ttgen/elsewhere.py` | Other departments' live timetables: which periods shared teachers/rooms are already busy |
| `src/ttgen/report.py` | CSV and printable HTML sheets per class, teacher, room |
| `src/ttgen/web.py` | The web API: solve, inspect, samples, saved setups |
| `src/ttgen/publish.py` | Publishing, versions, going live, the teacher/student portal |
| `src/ttgen/accounts.py` | Sign-in, sessions, roles, the user admin API, login throttling |
| `src/ttgen/store.py` | The SQLite database: accounts, publications, saved setups, drafts, departments, college lists, holds, activity. Numbered migrations |
| `src/ttgen/jobs.py` | The queue that generating runs in, in the background |
| `src/ttgen/college.py` | Checks a setup's teachers and rooms against the college list |
| `src/ttgen/settings.py` | Settings from environment variables (`TTGEN_*`) |
| `src/ttgen/cli.py` | The `tt` command: `check`, `workload`, `solve`, `serve`, `user`, `backup` |
| `src/ttgen/static/` | The pages: `index.html` (Build), `published.html`, `people.html`, `college.html`, `portal.html`, `login.html` |
| `tests/` | 151 tests: solver rules, the site over real HTTP, departments, roles, college list, students, free periods, safety |
| `data/` | Example setups. `amcs_sem2.yaml` is transcribed from the real AMCS Sem-2 timetable |
| `docs/USER_GUIDE.md`, `docs/DEPLOY.md` | For the timetable office, and for whoever runs the server |

The rule list with numbers is in `README.md` ("Hard constraints").

---

## 4. What is done

**Timetabling**
- 20 hard rules, each enforced by the solver and re-checked by the checker:
  - no class, teacher or room in two places at once
  - labs inside two-period blocks, on different days
  - elective groups at the same time
  - teacher availability, daily limit and longest run
  - home classrooms; pinned and locked periods
  - other departments' bookings (H19)
  - at most N free periods a week per class (H20)
- Soft rules: free periods pushed to the ends of days, fewer days on campus for
  visiting staff, fewer room changes, labs spread out.
- When no timetable is possible it says why, in words.
- Mid-term change: reopen a published version and change as little as possible.

**The site**
- Three roles: administrator, teacher, student. Temporary passwords must be
  changed at first sign-in. Bulk student import. Reset and disable accounts.
- Every published version is kept; roll back; take down; CSV and print export.
- Several departments, each with its own live timetable. Shared teachers and
  rooms never clash. A teacher who teaches in several departments sees one week.

**Security already in place**
- Passwords stored as salted hashes; session tokens stored hashed.
- Sign-in cookie is HttpOnly and SameSite=Lax; `Secure` once
  `TTGEN_SECURE_COOKIES=1`.
- Requests from other websites are refused (Origin check).
- Repeated wrong passwords are slowed down; the error does not reveal whether a
  username exists.
- Every API call checks the role. Teachers and students cannot see other
  people's weeks or any admin page.
- The last administrator cannot remove themself.
- Publishing a clash is refused, and the clash check plus going live is one
  atomic step (fixed 2026-11-21: two departments published at once could both
  go live).
- At most `TTGEN_MAX_SOLVES` (default 2) generations at once, so the server
  cannot run out of memory and take the portal down.

**Tested**
- 151 automated tests pass.
- On a local server:
  - a 32-step end-to-end test
  - a two-department test
  - a free-period test: AMCS with a 7-period day gives every class 2 or fewer
    free periods in 3 runs out of 3
- Pages checked in a browser.

---

## 5. Not done yet, most important first

Built on 2026-11-25 and no longer on this list: department administrators,
the college list of teachers and rooms, college-wide holds, the activity log,
drafts that survive a restart, background generation, student batches and
electives, `tt backup`, and `tt solve --live`. See CHANGELOG.md.

### Must do before real students use it
1. **Docker has never been run.** It needs installing (sudo). Run the steps in
   `docs/DEPLOY.md` once on a test machine.
2. **HTTPS.** Put Caddy, nginx or the college proxy in front, then set
   `TTGEN_SECURE_COOKIES=1`. Without it passwords cross the network in clear.
3. **Schedule the backup.** `tt backup` exists; add the nightly cron line from
   DEPLOY.md, copy the backups off the server, and **try one restore**.
4. **Fill the College page.** Add every department, then import the college
   list of teachers and rooms with the IDs every department will use. Once it
   is complete, set `TTGEN_REQUIRE_COLLEGE_LIST=1`.
5. **Real data.** Only AMCS Semester 2 is entered. Class IDs must be unique
   across the college.
6. **The free-period rule vs AMCS.** With 8 periods a day, AMCS classes have
   6–7 free periods. To meet "at most 2", either drop the 16:20 period (tested:
   works) or add ~5 taught periods per class (library, tutorial, mentoring)
   with a teacher for each. This is a decision for the department, not code.
7. **An outside security review**, and the college's sign-off on holding
   student names and roll numbers. Neither has happened.

### Not checked yet
- The phone layout of the portal (one day at a time) is written but has not
  been looked at on a phone or at phone width.
- The "Add from college list" dialog in Build and the People form's batch and
  electives fields have not been clicked through in a browser. Their server
  side is covered by tests.
- Nothing has been load-tested with a whole college signing in at once.

### Still missing
8. **Open electives and common lectures across classes or departments.** A
   subject belongs to one class. College-wide holds only keep a time empty.
9. **Joint solving.** Departments are fitted one after another around those
   already live. If a later department cannot fit, an earlier one must be
   taken down and regenerated by hand.
10. **Different numbers of periods on different days** (a half Saturday) needs
    blocked slots as a workaround.
11. **Teacher logins and departments.** A teacher login made by a college
    administrator without choosing a department is managed only by college
    administrators. Choose the teacher's home department when adding them if
    the department office should be able to reset their password.

### Can wait
- Email, notifications, "forgot password" by email (admins reset passwords
  today).
- College single sign-on, two-factor sign-in, calendar (.ics) export.
- Very big setups: 20 classes took 3 minutes and 1.9 GB and gave weaker
  results. Keep one setup to about 4–8 classes.
- The sign-in brake and the generation queue live in memory; a restart
  clears them.

### Rules for running it
- Run **one** server process. A second one on the same database refuses to
  start.
- Publish the departments that share the most teachers **first**. Each later
  department fits around the ones already live.

---

## 6. The road to live

1. **Code.** Merge #3 → #4 → #5, commit and merge `aniruktha/college-rollout`,
   run `uv run pytest`.
2. **Server.** 4+ cores, 4 GB+ RAM. Install Docker. `cp .env.example .env`,
   set `TTGEN_ORG_NAME`. `docker compose up -d --build`. Create the
   college administrator **before** the site is reachable from outside.
   Then on the College page add the departments and import the teacher and
   room lists, and on People give each department's office an administrator
   account with its department.
3. **Network.** HTTPS, only port 443 open, `TTGEN_SECURE_COOKIES=1`.
4. **Backups.** Nightly backup off the server; one practice restore.
5. **Pilot.** AMCS only.
   - Settle the free-period setup.
   - Generate, have the office compare it with reality, then publish.
   - Give a few teachers and one class logins for a week; collect problems.
6. **Expand.** Next department with matching teacher and room IDs: generate,
   check, publish. Repeat.
7. **Before going college-wide**, settle items 8–9 of section 5 with the
   departments that share electives.

**Verdict.** Ready for a supervised roll-out department by department, once
HTTPS, scheduled backups and the college list are in place. Departments that
share open electives still need those slots agreed by hand.

---

## 7. Everyday commands

```bash
uv sync                                   # install
uv run pytest                             # all tests (expect 151 passed)
uv run tt --data data/amcs_sem2.yaml check     # find impossibilities
uv run tt --data data/amcs_sem2.yaml solve --time 60
uv run tt serve --port 8000               # the site (see DEPLOY.md for real use)
uv run tt user list | add | passwd        # accounts from the server shell
```
