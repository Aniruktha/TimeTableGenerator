# Changelog

## Unreleased: fixes from an end-to-end pass

- When a department's timetable is taken down, its students and teachers now
  see "No timetable published yet". They were told their account "isn't
  linked" and shown another department's title.
- People: a row's action menu is no longer cut off when the list is short.

## Unreleased: a demo college

- `tt demo` fills an empty site with seven departments (the real AMCS slice
  and six invented ones, four classes each): departments, college lists, a
  college-wide hold, a published timetable per department, and about 200
  logins for a college administrator, department offices, teachers and
  students. It refuses to run on a site that already has accounts.
- `data/demo_*.yaml`: the six invented departments as setups. They share a
  Science & Humanities teaching pool and the physics and chemistry labs.

## Unreleased: ready for a whole college

**Who can do what**
- Administrators now come in two kinds. A **department administrator** (an
  admin account with a department) builds, publishes and manages people for
  that department only. A **college administrator** (no department) works on
  every department and manages departments, administrators, the college lists
  and college-wide holds. Existing administrators become college
  administrators.
- Departments are a list kept on the new **College** page, picked from a menu
  in Build instead of typed.
- Saved setups live in the database, per department. Two departments can use
  the same title, and saving over a setup someone else changed since you
  opened it is refused. Setups saved as files by earlier versions are imported
  on first start.

**Shared teachers and rooms**
- The College page holds one list of every teacher and room with fixed IDs
  (CSV import). Build adds teachers and rooms from it, and warns when a setup
  uses one that is not on the list or looks like a listed one under another
  ID. `TTGEN_REQUIRE_COLLEGE_LIST=1` refuses to publish until everyone is
  listed.
- **College-wide holds**: a day and time range no department may timetable,
  matched by clock time.
- A teacher or student login must point at a real teacher or class.

**Generating**
- Generate runs in the background. The page shows time elapsed, the place in
  the queue and a **Stop** button that keeps the best timetable found so far.
  Requests beyond `TTGEN_MAX_SOLVES` wait in a queue (`TTGEN_SOLVE_QUEUE`,
  default 10) instead of being refused.
- Generated timetables are kept in the database for 14 days, so a restart no
  longer loses an unpublished one.
- Build keeps unsaved work in the browser and offers to bring it back.

**What people see**
- Students can have a lab batch and a list of electives (People, or the
  `batch` and `electives` columns of the student CSV) and then see only those.
- A teacher's period in another department that fits no period of their main
  week is listed under "Also teaching" instead of being dropped.
- On a phone the week is shown one day at a time.

**Safety**
- The checker now verifies that parallel lab batches meet at the same time
  (H15), and reports a timetable row that matches no subject, batch, slot or
  teacher instead of crashing.
- A week that makes no sense is refused on load: duplicate days or periods,
  times that are not `HH:MM`, a period that ends before it starts, overlapping
  periods, lab blocks that are not two adjacent periods.
- Bookings in another department that could not be matched (different day
  names, missing times) are pointed out instead of silently ignored.
- Every administrator action and failed sign-in is recorded and shown on
  College → Activity. The server logs one line per event.
- Cross-site requests are refused by `Origin`, `Referer` or `Sec-Fetch-Site`;
  uploads over `TTGEN_MAX_BODY_MB` are refused; a Content-Security-Policy is
  sent.
- `X-Forwarded-For` is believed only from `TTGEN_TRUSTED_PROXIES` (default
  this machine). `compose.yaml` publishes the port on 127.0.0.1 only.
- A second server on the same database refuses to start. The database itself
  now allows only one live version per department.
- `tt backup` copies the database safely while the site runs.
- `tt solve --live` keeps clear of other departments' live timetables and the
  college holds, as the site does.
- Each search uses cores ÷ `TTGEN_MAX_SOLVES` threads
  (`TTGEN_SOLVER_WORKERS` overrides).

## Unreleased: free-period limit

- New setting `max_free_per_week` (Build → Start: "Most free periods a class
  may have in a week"; new setups start at 2). Every untaught period counts.
  A class over it is refused before generating, with how many periods to add
  or how short the day must be. The verifier re-counts it (H20), and an
  impossible result names the limit. Setups without it have no limit.
- Two departments published at the same moment can no longer both go live
  when they clash: the clash check and going live are one step.
- At most `TTGEN_MAX_SOLVES` (default 2) timetables generate at once, so a
  burst of Generate clicks cannot starve the students' portal of memory.

## Unreleased: several departments

- Each department has its own live timetable. Publishing, rolling back and
  taking down affect only that department.
- A department generated after others are live keeps the teachers and rooms
  it shares with them clear of the periods they already have there (H19).
  Departments are matched by clock time, so different bell timings still
  line up. A shared teacher's daily cap and longest run count every
  department.
- Publishing and making a version live are refused if they would clash with
  another department's live timetable. A class ID used by two departments is
  refused too.
- When no timetable fits around the other departments, the explanation names
  the teacher or room and the department.
- A teacher's portal shows one week across every department they teach in. A
  student sees their own department's timetable.
- The Build start page has a Department field. The AMCS sample is tagged
  `AMCS`, and a made-up `second_dept_demo` sample shares three teachers and a
  lab with it.
- Databases from 1.0 are upgraded in place. The old live timetable stays live,
  with no department.

## 1.0.0 — 2026-11-06

First release meant to be run for real.

**Sign-in and roles**
- One sign-in page with Student, Teacher and Admin tabs. A first-run screen
  creates the administrator.
- Temporary passwords that must be changed at first sign-in. Passwords are
  stored as scrypt hashes. Sessions use HttpOnly SameSite cookies stored as
  digests.
- Failed sign-ins are slowed per username and per address. Cross-site POSTs
  are refused, and security headers are sent on every response.

**Publishing**
- Publish a generated timetable as a numbered version. Make an older version
  live again, take the timetable down, or delete old versions.
- Every version keeps its CSV, its print-ready HTML and its setup, so
  reopening it in Build re-plans from it.

**Portal for teachers and students**
- Today's periods first (Now / Next), subject and faculty cards, the full week
  with labs merged into one block, and a one-page print layout.
- Administrators can preview any class or teacher.

**People**
- Add one login, add every teacher from the live timetable in one click, or
  import students from CSV.
- Reset a password, disable or delete a login, see who hasn't signed in yet.
  The last administrator cannot be removed.

**Shipping**
- `tt serve` for servers. `tt user add | passwd | list` for account recovery
  from the shell.
- Dockerfile and compose file, settings from the environment, and a
  `/healthz` endpoint.
- Deployment guide and user guide in `docs/`.

**Fixes**
- `tt web` no longer reports a port as busy just after a restart.

The solver and its rules (H1–H18, R1–R2) are unchanged from the
core-correctness work this branch starts from.
