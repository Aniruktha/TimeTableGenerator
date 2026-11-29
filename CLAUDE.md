# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

College timetable generator: a CP-SAT (OR-Tools) solver, an independent verifier, a FastAPI web builder, and a sign-in portal for admins, teachers and students. Python ≥3.12, managed with `uv`. Package `ttgen` lives in `src/ttgen/`, and the console script is `tt`.

## Commands

```bash
uv sync                                          # install (dev group includes pytest)
uv run pytest                                    # full suite (spins up real uvicorn servers)
uv run pytest tests/test_model.py                # one file
uv run pytest tests/test_model.py -k lab         # one test / pattern
uv run tt --data data/tiny_demo.yaml solve       # solves in <1s, good smoke test
uv run tt --data data/amcs_sem2.yaml check       # preflight impossibility checks
uv run tt --data data/amcs_sem2.yaml solve --time 60 --rooms   # real instance, 60-120s
uv run tt solve --baseline out/timetable.csv     # re-plan from a published CSV
uv run tt web                                    # dev site at http://127.0.0.1:8000
uv run tt serve --port 8000                      # real deployment: all addresses, behind a proxy
uv run tt user list | add | passwd               # accounts from the shell
uv run tt backup                                 # online copy of the site database
TTGEN_HOME=/tmp/tt-demo uv run tt demo           # fill an EMPTY site with a 7-department demo college (~4 min)
```

No lint or format config is committed. `ruff` has been run ad hoc (`uvx ruff check src tests`).

## Architecture

**Pipeline (used identically by CLI and web):**
`data.py` (YAML/JSON → `Instance`, rejects bad or deprecated fields with messages) → `elsewhere.apply` (web only: block slots that shared teachers and rooms already use in other departments' live timetables, mapped by clock time) → `preflight.check` (counting arguments that explain infeasibility before solving) → `model.py` `TimetableModel` (CP-SAT: hard rules H1–H20, then weighted soft rules) → `verify.py` (independent re-derivation of every hard rule; `tt solve` exits non-zero and publish is refused if it objects) → `report.py` (class/staff/room views, CSV + HTML exports; the CLI and browser share these functions).

- `config.py`: the time grid (periods, breaks, the **legal** two-period lab blocks) and soft-constraint weights. Weights can be overridden per instance in YAML.
- `types.py`: `Meeting` / `Solution` are kept free of OR-Tools so report, verify and web don't import the solver.
- `model.explain()`: when the solver proves infeasibility, each relaxable rule gets an assumption literal and the conflicting subset comes back as sentences. New relaxable hard rules should register through `_guard`/`_add` with a human-readable text.
- `baseline.py`: re-planning. A published CSV becomes a baseline, moved periods and room changes are penalised (R1/R2), and `locked` rows are hard (H18).

**Web/portal layer:**
- `web.py`: the FastAPI app, builder API (`/api/inspect`, `/api/solve`, `/api/jobs/{id}`, samples, saved setups), the `/api/college/*` API (departments, college lists, holds, activity), page routes, and the request-guard middleware (`cross_site`, body-size cap, CSP). `POST /api/solve` runs validation and preflight inline, then returns `202 {job}`; the search runs on `jobs.Queue` (`TTGEN_MAX_SOLVES` workers, `TTGEN_SOLVE_QUEUE` waiting, 429 only when the line is full) and the page polls `GET /api/jobs/{id}`. Cancelling sets a `threading.Event` that `TimetableModel.solve(stop=...)` watches.
- Drafts: every generated timetable is written to the `drafts` table (`store.add_draft`) and cached in `_results`. `_lookup` rebuilds `Instance` + `Solution` from the draft after a restart; publish re-verifies it.
- `publish.py`: publishing looks up the draft, re-runs `verify`, snapshots it, then **re-checks cross-department clashes and writes the publication under a single process lock** (`_going_live`). This is why deployment must be **one server process**; `web.hold_server_lock` (an `flock` on `state/server.lock`) refuses a second one, and a partial unique index allows one live version per department. It also serves each person's slice of the live timetable (`/my`), filtered by a student's `batch`/`electives`.
- `accounts.py`: sessions, throttling, the users API, and **department scoping**. An admin with `users.department` set is a department admin; with none, a college admin (`User.is_college_admin`). Use `scope(user)`, `check_department(user, dept)` and `require_college` on any new admin endpoint; every existing one is scoped.
- `store.py`: SQLite. `SCHEMA` is the 1.0 layout; **add tables and columns by appending a function to `MIGRATIONS`** (tracked by `PRAGMA user_version`), never by editing `SCHEMA` or an old step. `store.audit(user, action, ...)` records every admin change; call it from new mutating endpoints.
- `college.py`: checks a setup's teacher and room IDs against the college lists (`name_key` matches one person written several ways).
- `settings.py`: everything from `TTGEN_*` env vars, read on every call and never cached, so tests can redirect state dirs.
- `static/`: plain HTML/JS pages (Build = `index.html`, `published.html`, `people.html`, `college.html`, `portal.html`, `login.html`) sharing `app.js`/`app.css`. There is no frontend build step. Pages use inline scripts, which the CSP allows; anything loaded from another origin is blocked.

**Multi-department:** each department has one live publication. Teachers and rooms are matched across departments **by ID**, so a shared teacher or room must use the identical ID everywhere, and class IDs must be unique college-wide. `web.with_others(inst)` applies other departments' live bookings and college holds; inspect, solve, draft lookup and `tt solve --live` all go through it. Plain `tt solve` ignores other departments.

## Conventions and gotchas

- The hard/soft constraint tables with their H/S numbers and the functions that implement them are in README.md ("Hard constraints" / "Soft constraints"). Keep that table, `model.py` and `verify.py` in sync when adding or changing a rule. Every hard rule must be enforced in the model **and** re-checked independently in `verify.py`, plus a test.
- H7: labs may only use the grid's declared legal blocks, never just any two consecutive periods (a break can sit between them).
- Free periods are a **weekly** quantity (`max_free_per_week`, H20). The old per-day class fields (`min_periods_per_day`, `max_periods_per_day` on a class, `free_policy`, `load_imbalance`/`free_bunching` weights) are deliberately **refused on load**, not ignored. Staff `max_periods_per_day` (H14) still exists.
- Staff assignment is input. The solver picks only *when* and *where*, never *who*. A lab with N staff is N parallel sections (N staff, N rooms, one class-period).
- Tests: `tests/conftest.py`'s `server` fixture starts a real uvicorn server per module with `TTGEN_STATE_DIR`/`TTGEN_SAVED_DIR` pointed at a tmp dir, and `Client` drives it over HTTP with a cookie jar. Use `Client.solve(body)` to post a solve and wait for its job, and `make_account(...)` for a signed-in second user. Login throttling is reset before every test.
- Runtime state under `data/state/` is gitignored user data (`data/saved/` is only read once, to import old file-based setups). `data/*.yaml` are the bundled examples shown in the Build library. `data/demo_*.yaml` are generated from `src/ttgen/demo.py` (invented data); change the module and run `tt demo --write-setups`, never edit the files.
- docs/HANDOVER.md tracks project state, open PRs/merge order and the go-live checklist. docs/DEPLOY.md covers Docker/HTTPS/backups. CHANGELOG.md is maintained. Update these when behaviour changes.
