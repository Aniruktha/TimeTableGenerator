"""HTTP front end: the same solver, driven from a browser.

The browser never solves anything -- CP-SAT is a native library, so the model
is built and searched server-side and only the resulting `Meeting` list
crosses the wire.  The page then renders that list into the three views people
actually want (class grid, staff week, room occupancy) and offers the CSV/HTML
exports, which are produced by the identical `report` functions the CLI uses.

Run it with ``tt web`` (or ``uvicorn ttgen.web:app --reload`` while editing).
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
import uuid
from collections import OrderedDict
from dataclasses import asdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__, accounts, publish, settings, store
from . import baseline as baseline_mod
from . import data as data_mod
from . import college as college_mod
from . import elsewhere, jobs, preflight, report, verify
from .accounts import require_admin
from .config import Weights
from .data import Instance, InstanceError
from .model import TimetableModel, explain
from .types import Meeting, Solution

STATIC = Path(__file__).parent / "static"

# A solve can take a minute; the page must not be able to queue up an
# unbounded amount of native solver work, so the request-supplied limit is
# clamped rather than trusted.
MAX_TIME_LIMIT = 300.0
MAX_YAML_BYTES = 2 * 1024 * 1024

# Each search uses every core and, for a big department, up to 2 GB.  The same
# process serves the students' portal, so only this many run at once; a
# further request is told to try again instead of piling on.
def _env_int(name: str, default: int, low: int = 1) -> int:
    try:
        return max(low, int(os.environ.get(name, "") or default))
    except ValueError:
        return default


MAX_SOLVES = _env_int("TTGEN_MAX_SOLVES", 2)
# Searches beyond MAX_SOLVES wait in line; only a full line is refused.
solve_queue = jobs.Queue(MAX_SOLVES, _env_int("TTGEN_SOLVE_QUEUE", 10, low=0))


def solver_workers() -> int:
    """Search threads per solve, so that MAX_SOLVES solves fit the machine's cores."""
    explicit = os.environ.get("TTGEN_SOLVER_WORKERS")
    if explicit:
        return _env_int("TTGEN_SOLVER_WORKERS", 4)
    return max(1, (os.cpu_count() or 4) // MAX_SOLVES)


MAX_BODY_BYTES = _env_int("TTGEN_MAX_BODY_MB", 5) * 1024 * 1024

# Generated timetables, so the downloads and Publish use exactly the timetable
# the user is looking at instead of re-solving and finding another one.  Every
# one is also saved as a draft in the database (store.add_draft); this is only
# a cache in front of that.
_CACHE_SIZE = 32
_results: "OrderedDict[str, tuple[Instance, Solution, set]]" = OrderedDict()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    accounts.bootstrap_from_env()
    yield


app = FastAPI(title="Timetable", version=__version__, docs_url=None, redoc_url=None,
              lifespan=_lifespan)

# Every builder endpoint (samples, setups, solve, exports) is administrators
# only; the portal and sign-in routes are declared in their own modules.
api = APIRouter(dependencies=[Depends(require_admin)])


# --------------------------------------------------------------------------- #
# Sample instances
# --------------------------------------------------------------------------- #


def data_dir() -> Path:
    """Where the bundled sample YAML lives.

    Repo checkout is the normal case; the env var is the escape hatch for an
    installed wheel, where ``data/`` sits outside the package.
    """
    env = os.environ.get("TTGEN_DATA_DIR")
    if env:
        return Path(env)
    repo = Path(__file__).resolve().parents[2] / "data"
    return repo if repo.is_dir() else Path.cwd() / "data"


def _samples() -> list[dict[str, Any]]:
    out = []
    for path in sorted(data_dir().glob("*.yaml")):
        try:
            inst = data_mod.load(path)
        except (InstanceError, KeyError, ValueError, yaml.YAMLError):
            continue  # a broken file in data/ should not break the picker
        out.append(
            {
                "id": path.stem,
                "name": inst.name,
                "groups": len(inst.groups),
                "courses": len(inst.courses),
                "staff": len(inst.staff),
                "rooms": len(inst.rooms),
                "slots": inst.grid.n_slots,
                "bytes": path.stat().st_size,
            }
        )
    return out


@api.get("/api/samples")
def list_samples() -> dict[str, Any]:
    return {"samples": _samples()}


@api.get("/api/samples/{sample_id}", response_class=PlainTextResponse)
def get_sample(sample_id: str) -> str:
    path = data_dir() / f"{sample_id}.yaml"
    # `sample_id` comes from the URL: resolve and confirm it is still inside
    # data/ so "../../etc/passwd" cannot be read.
    if not path.resolve().is_relative_to(data_dir().resolve()) or not path.is_file():
        raise HTTPException(404, f"no sample named {sample_id!r}")
    return path.read_text(encoding='utf-8')


# --------------------------------------------------------------------------- #
# Saved setups -- the user's own instances, kept beside the bundled ones so
# the browser is self-sufficient and nobody has to go rummaging in Downloads.
# --------------------------------------------------------------------------- #

def _describe(meta: dict[str, Any]) -> dict[str, Any]:
    raw = meta["setup"]
    grid = raw.get("grid") or {}
    days = len(grid.get("days") or [1] * 5)
    periods = len(grid.get("periods") or [1] * 8)
    return {
        "id": meta["id"],
        "name": meta["title"],
        "department": meta["department"],
        "groups": len(raw.get("groups") or []),
        "courses": len(raw.get("courses") or []),
        "staff": len(raw.get("staff") or []),
        "rooms": len(raw.get("rooms") or []),
        "slots": days * periods,
        "saved_at": meta["saved_at"],
        "updated_by": meta["updated_by"],
        "version": meta["version"],
    }


def _setup_for(setup_id: str, user: store.User) -> dict[str, Any]:
    got = store.get_setup(int(setup_id)) if setup_id.isdigit() else None
    if got is None:
        raise HTTPException(404, "that setup is no longer here")
    accounts.check_department(user, got["department"])
    return got


@api.get("/api/saved")
def list_saved(user: store.User = Depends(require_admin)) -> dict[str, Any]:
    """The setups kept on this site -- a department administrator's own department's."""
    return {"saved": [_describe(m) for m in store.list_setups(accounts.scope(user))]}


@api.get("/api/saved/{setup_id}", response_class=PlainTextResponse)
def get_saved(setup_id: str, user: store.User = Depends(require_admin)) -> Response:
    got = _setup_for(setup_id, user)
    text = yaml.safe_dump(got["setup"], sort_keys=False, allow_unicode=True, width=100)
    # The editor sends this back when saving, so a save on top of someone
    # else's newer one is refused instead of silently replacing it.
    return PlainTextResponse(text, headers={"X-Setup-Version": str(got["version"])})


@api.delete("/api/saved/{setup_id}")
def delete_saved(setup_id: str, user: store.User = Depends(require_admin)) -> dict[str, Any]:
    got = _setup_for(setup_id, user)
    store.delete_setup(int(setup_id))
    store.audit(user, "deleted setup", department=got["department"], target=got["title"])
    return {"deleted": setup_id}


# --------------------------------------------------------------------------- #
# The college: departments and college-wide holds
# --------------------------------------------------------------------------- #

college = APIRouter(prefix="/api/college", tags=["college"],
                    dependencies=[Depends(require_admin)])


@college.get("/departments")
def departments(user: store.User = Depends(require_admin)) -> dict[str, Any]:
    everything = store.list_departments(include_inactive=user.is_college_admin)
    live = {p["department"].casefold() for p in store.list_publications() if p["current"]}
    return {
        "departments": [d | {"live": d["code"].casefold() in live} for d in everything],
        "mine": accounts.scope(user),
    }


class DepartmentBody(BaseModel):
    code: str
    name: str = ""
    active: bool = True


@college.post("/departments")
def save_department(body: DepartmentBody,
                    user: store.User = Depends(accounts.require_college)) -> dict[str, Any]:
    try:
        saved = store.save_department(body.code, body.name, body.active)
    except store.StoreError as exc:
        raise HTTPException(400, str(exc)) from exc
    store.audit(user, "saved department", department=saved["code"], target=saved["name"],
                active=saved["active"])
    return {"department": saved}


@college.get("/holds")
def holds() -> dict[str, Any]:
    return {"holds": store.list_holds()}


class HoldBody(BaseModel):
    day: str
    start: str
    end: str
    label: str = ""


@college.post("/holds")
def add_hold(body: HoldBody, user: store.User = Depends(accounts.require_college)) -> dict[str, Any]:
    """A time when no department may timetable anything (a common hour)."""
    day = body.day.strip().upper()
    if not day.isalpha() or len(day) > 12:
        raise HTTPException(400, "give the day as it appears in timetables, e.g. WED")
    try:
        start = data_mod._clock(body.start, "start")
        end = data_mod._clock(body.end, "end")
    except InstanceError as exc:
        raise HTTPException(400, str(exc)) from exc
    if start >= end:
        raise HTTPException(400, "the hold must end after it starts")
    hold = store.add_hold(day, body.start.strip(), body.end.strip(), body.label.strip()[:80])
    store.audit(user, "added college hold", department="",
                target=f"{day} {hold['start']}-{hold['end']}", label=hold["label"])
    return {"hold": hold}


@college.delete("/holds/{hold_id}")
def delete_hold(hold_id: int,
                user: store.User = Depends(accounts.require_college)) -> dict[str, Any]:
    store.delete_hold(hold_id)
    store.audit(user, "removed college hold", department="", target=f"hold {hold_id}")
    return {"deleted": hold_id}


class StaffRow(BaseModel):
    id: str
    name: str = ""
    kind: str = "internal"
    department: str = ""
    active: bool = True


class RoomRow(BaseModel):
    id: str
    kind: str = "classroom"
    capacity: int = 40
    building: str = ""
    facilities: list[str] = Field(default_factory=list)
    active: bool = True


class StaffRows(BaseModel):
    rows: list[StaffRow]


class RoomRows(BaseModel):
    rows: list[RoomRow]


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}$")
_STAFF_KINDS = {"internal", "visiting", "other_dept"}


@college.get("/staff")
def college_staff() -> dict[str, Any]:
    return {"staff": store.list_college_staff()}


@college.get("/rooms")
def college_rooms() -> dict[str, Any]:
    return {"rooms": store.list_college_rooms()}


def _sort_rows(rows, vet) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ok, failed = [], []
    for i, row in enumerate(rows, start=1):
        try:
            ok.append(vet(row))
        except ValueError as exc:
            failed.append({"row": i, "id": row.id, "error": str(exc)})
    return ok, failed


@college.post("/staff")
def save_college_staff(body: StaffRows,
                       user: store.User = Depends(accounts.require_college)) -> dict[str, Any]:
    """Add or update teachers on the college list (by id); bad rows are reported."""
    if len(body.rows) > 5000:
        raise HTTPException(400, "send at most 5000 rows at a time")
    known = {d["code"].casefold(): d["code"] for d in store.list_departments(True)}

    def vet(r: StaffRow) -> dict[str, Any]:
        if not _ID.match(r.id.strip()):
            raise ValueError("an id is letters, digits, dots, dashes or underscores, e.g. JANANI_K")
        kind = r.kind.strip().lower() or "internal"
        kind = {"regular": "internal"}.get(kind, kind)
        if kind not in _STAFF_KINDS:
            raise ValueError("type is regular, visiting or other_dept")
        dept = r.department.strip()
        if dept and dept.casefold() not in known:
            raise ValueError(f"there is no department called {dept!r}")
        return {"id": r.id.strip(), "name": r.name.strip() or r.id.strip(), "kind": kind,
                "department": known.get(dept.casefold(), ""), "active": r.active}

    ok, failed = _sort_rows(body.rows, vet)
    store.save_college_staff(ok)
    if ok:
        store.audit(user, "updated college teachers", department="",
                    target=", ".join(r["id"] for r in ok[:5]) + (" …" if len(ok) > 5 else ""),
                    count=len(ok))
    return {"saved": len(ok), "failed": failed}


@college.post("/rooms")
def save_college_rooms(body: RoomRows,
                       user: store.User = Depends(accounts.require_college)) -> dict[str, Any]:
    if len(body.rows) > 5000:
        raise HTTPException(400, "send at most 5000 rows at a time")

    def vet(r: RoomRow) -> dict[str, Any]:
        if not _ID.match(r.id.strip()):
            raise ValueError("a room id is letters, digits, dots, dashes or underscores, e.g. M201")
        kind = r.kind.strip().lower() or "classroom"
        if kind not in ("classroom", "lab"):
            raise ValueError("type is classroom or lab")
        if r.capacity < 1:
            raise ValueError("seats must be at least 1")
        return {"id": r.id.strip(), "kind": kind, "capacity": r.capacity,
                "building": r.building.strip() or r.id.strip()[:1],
                "facilities": [f.strip() for f in r.facilities if f.strip()],
                "active": r.active}

    ok, failed = _sort_rows(body.rows, vet)
    store.save_college_rooms(ok)
    if ok:
        store.audit(user, "updated college rooms", department="",
                    target=", ".join(r["id"] for r in ok[:5]) + (" …" if len(ok) > 5 else ""),
                    count=len(ok))
    return {"saved": len(ok), "failed": failed}


@college.get("/activity")
def activity(before: int | None = None, limit: int = 100,
             user: store.User = Depends(require_admin)) -> dict[str, Any]:
    """Who did what: everything for a college administrator, a department's own otherwise."""
    return {"activity": store.list_audit(accounts.scope(user), limit, before)}


def college_check(inst: Instance) -> dict[str, Any]:
    return college_mod.check(inst, store.list_college_staff(), store.list_college_rooms())


def require_college_lists() -> bool:
    return os.environ.get("TTGEN_REQUIRE_COLLEGE_LIST", "").strip().lower() in ("1", "true", "yes", "on")


# --------------------------------------------------------------------------- #
# Parsing
# --------------------------------------------------------------------------- #


class InstanceBody(BaseModel):
    """An instance arrives either as YAML text or as the equivalent mapping.

    The form-based UI holds the mapping directly and never has to generate
    YAML in the browser; the file-import path still sends text.
    """

    yaml_text: str | None = Field(default=None, alias="yaml")
    instance: dict[str, Any] | None = None
    weights: dict[str, int] | None = None

    model_config = {"populate_by_name": True}


class SolveBody(InstanceBody):
    time: float = 30.0
    seed: int = 0
    # The timetable to stay close to: rows shaped like the CSV export
    # (group, course, batch, day, period, room, locked).
    baseline: list[dict[str, Any]] | None = None


def _raw(body: InstanceBody) -> dict[str, Any]:
    """Whichever form it came in, end up with one validated mapping."""
    if body.instance is not None:
        raw = body.instance
    elif body.yaml_text is not None:
        if len(body.yaml_text.encode()) > MAX_YAML_BYTES:
            raise HTTPException(400, "that file is larger than 2 MB")
        try:
            raw = yaml.safe_load(body.yaml_text)
        except yaml.YAMLError as exc:
            raise HTTPException(400, f"the file is not valid YAML: {exc}") from exc
    else:
        raise HTTPException(400, "no instance was sent")
    if not isinstance(raw, dict):
        raise HTTPException(400, "the top level of the file must be a mapping")
    if body.weights:
        raw = {**raw, "weights": {**(raw.get("weights") or {}), **body.weights}}
    return raw


def _raw_for(body: InstanceBody, user: store.User) -> dict[str, Any]:
    """The mapping, held to the department this administrator may work on.

    A department administrator's setup is always their own department's: a
    blank department becomes theirs, another one is refused.
    """
    raw = dict(_raw(body))
    if not user.is_college_admin:
        named = elsewhere.clean_department(raw.get("department"))
        if not named:
            raw["department"] = user.department
        else:
            accounts.check_department(user, named)
    return raw


def with_others(inst: Instance) -> tuple[Instance, elsewhere.Bookings]:
    """`inst` kept clear of other departments' live timetables and college holds."""
    inst, found = elsewhere.apply(inst, publish.others(inst.department), store.list_holds())
    if found.held:
        try:            # a pinned period inside a college hold is a data error, said plainly
            data_mod.validate(inst)
        except InstanceError as exc:
            raise HTTPException(400, f"{exc} (that time is a college-wide hold)") from exc
    return inst, found


def _parse(body: InstanceBody) -> Instance:
    """Mapping -> validated Instance, with every failure mode as a 400."""
    return _parse_raw(_raw(body))


def _parse_raw(raw: dict[str, Any]) -> Instance:
    try:
        return data_mod.from_dict(raw)
    except InstanceError as exc:
        raise HTTPException(400, str(exc)) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(400, f"something is missing or malformed: {exc}") from exc


@api.post("/api/parse")
def parse(body: InstanceBody) -> dict[str, Any]:
    """Validate an uploaded file and hand the mapping back to the editor.

    Returned as-is rather than re-serialised from the `Instance`, so features
    the form does not expose (elective baskets, pinned slots) survive a
    load-edit-save round trip untouched.
    """
    raw = _raw(body)
    _parse(body)
    return {"instance": raw}


@api.post("/api/instance.yaml", response_class=PlainTextResponse)
def dump_instance(body: InstanceBody) -> Response:
    """The editor's current data as a YAML file, for saving and re-loading."""
    raw = _raw(body)
    _parse(body)
    text = yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, width=100)
    return Response(
        text,
        media_type="application/x-yaml",
        headers={"Content-Disposition": 'attachment; filename="timetable-setup.yaml"'},
    )


class SaveBody(InstanceBody):
    title: str = ""
    # The version the editor opened; None: save whatever is there now.
    version: int | None = None


@api.post("/api/saved")
def save_setup(body: SaveBody, user: store.User = Depends(require_admin)) -> dict[str, Any]:
    """Keep the editor's current data on this site, under its department.

    Refuses anything that will not load, so the library never holds setups
    that break the picker.  Two departments may use the same title.
    """
    raw = _raw_for(body, user)
    _parse_raw(raw)
    title = (body.title or raw.get("name") or "My timetable").strip()[:120]
    raw["name"] = title
    department = elsewhere.clean_department(raw.get("department"))
    try:
        meta, replaced = store.save_setup(department, title, raw, user.name, body.version)
    except store.Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    store.audit(user, "updated setup" if replaced else "saved setup", department=department,
                target=title)
    return {"id": meta["id"], "name": title, "replaced": replaced, "version": meta["version"]}


def _grid_payload(inst: Instance) -> dict[str, Any]:
    grid = inst.grid
    # A break sits before the first period of every block except the first --
    # the UI draws a divider there, matching the printed timetable.
    breaks = sorted({b[0] for b in grid.blocks} - {grid.periods[0]})
    return {
        "days": grid.days,
        "periods": [
            {"id": p, "start": grid.times[p][0], "end": grid.times[p][1]}
            for p in grid.periods
        ],
        "breaks": breaks,
        "n_slots": grid.n_slots,
    }


def _instance_payload(inst: Instance) -> dict[str, Any]:
    return {
        "name": inst.name,
        "department": inst.department,
        "max_free_per_week": inst.max_free_per_week,
        "grid": _grid_payload(inst),
        "groups": [
            {
                "id": gid,
                "name": g.name,
                "strength": g.strength,
                "home_room": g.home_room,
                "demand": inst.demand(gid),
                # weekly, by subtraction -- there is no per-day free count
                "free": inst.free_periods(gid),
                "lab_blocks": sum(
                    c.hours // 2 for c in inst.courses_of(gid) if c.is_lab
                ),
            }
            for gid, g in inst.groups.items()
        ],
        "staff": [
            {
                "id": sid,
                "name": s.name,
                "kind": s.kind,
                "unavailable": sorted([d, p] for d, p in s.unavailable),
                "max_consecutive": s.max_consecutive,
            }
            for sid, s in inst.staff.items()
        ],
        "rooms": [
            {"id": r.id, "kind": r.kind, "capacity": r.capacity, "building": r.building}
            for r in inst.rooms.values()
        ],
        "courses": [
            {
                "code": c.code,
                "title": c.title,
                "group": c.group,
                "kind": c.kind,
                "hours": c.hours,
                "sections": len(c.sections),
                "basket": c.basket,
            }
            for c in inst.courses
        ],
        "weights": vars(inst.weights),
    }


# --------------------------------------------------------------------------- #
# Inspect: everything `tt check` and `tt workload` print, as JSON
# --------------------------------------------------------------------------- #


@api.post("/api/inspect")
def inspect(body: InstanceBody, user: store.User = Depends(require_admin)) -> dict[str, Any]:
    inst = _parse_raw(_raw_for(body, user))
    inst, found = with_others(inst)
    problems = preflight.check(inst)
    workload = [
        {
            "name": name,
            "kind": kind,
            "periods": hours,
            "classes": groups,
            "blocked": len(
                next(s for s in inst.staff.values() if s.name == name).unavailable
            ),
        }
        for name, hours, groups, kind in preflight.workload_report(inst)
    ]
    return {
        "instance": _instance_payload(inst),
        "problems": problems,
        "feasible_so_far": not problems,
        "workload": workload,
        "elsewhere": found.summary({sid: m.name for sid, m in inst.staff.items()}),
        "college": college_check(inst),
    }


# --------------------------------------------------------------------------- #
# Solve
# --------------------------------------------------------------------------- #


def _remember(inst: Instance, sol: Solution, locked: set, *, raw: dict[str, Any],
              user_id: int | None) -> str:
    """Keep a generated timetable: in memory for speed, in the database to last."""
    rid = uuid.uuid4().hex[:12]
    store.add_draft(rid, inst.department, user_id, raw,
                    [asdict(mt) for mt in sol.meetings], [list(k) for k in sorted(locked)])
    _cache(rid, (inst, sol, locked))
    return rid


def _cache(rid: str, value: tuple[Instance, Solution, set]) -> None:
    _results[rid] = value
    _results.move_to_end(rid)
    while len(_results) > _CACHE_SIZE:
        _results.popitem(last=False)


def _penalty_payload(inst: Instance, sol: Solution) -> tuple[list[dict], int]:
    rows, total = [], 0
    for key, count in sorted(sol.penalties.items(), key=lambda kv: -kv[1]):
        weight = getattr(inst.weights, key, 0)
        cost = weight * count
        total += cost
        rows.append(
            {
                "key": key,
                "label": report.SOFT_LABELS.get(key, key),
                "count": count,
                "weight": weight,
                "cost": cost,
            }
        )
    return rows, total


@api.post("/api/solve")
def solve(body: SolveBody, user: store.User = Depends(require_admin)) -> Response:
    """Check the setup, then start searching in the background.

    The checks that need no search (bad data, arithmetic impossibilities,
    locks that cannot hold) answer at once, as before.  Otherwise the answer
    is ``202 {"job": id}``: ask ``GET /api/jobs/{id}`` how it is going.
    """
    raw = _raw_for(body, user)
    inst = _parse_raw(raw)
    # Shared teachers and rooms keep clear of what other departments' live
    # timetables already give them, and nobody is timetabled in a college hold.
    inst, found = with_others(inst)
    shared = found.summary({sid: m.name for sid, m in inst.staff.items()})

    entries = None
    if body.baseline:
        try:
            entries = baseline_mod.from_rows(body.baseline)
        except ValueError as exc:
            raise HTTPException(400, f"the previous timetable could not be read: {exc}") from exc

    problems = preflight.check(inst)
    if entries:
        problems += baseline_mod.lock_problems(inst, entries)
    if problems:
        return JSONResponse({
            "ok": False,
            "stage": "preflight",
            "problems": problems,
            "instance": _instance_payload(inst),
            "elsewhere": shared,
            "college": college_check(inst),
        })

    time_limit = max(1.0, min(float(body.time), MAX_TIME_LIMIT))

    def work(stop: threading.Event) -> dict[str, Any]:
        return _search(inst, raw, entries, shared, time_limit, body.seed, stop, user.id)

    try:
        job = solve_queue.submit(work, user_id=user.id, department=inst.department,
                                 time_limit=time_limit)
    except jobs.QueueFull as exc:
        raise HTTPException(429, str(exc)) from exc
    return JSONResponse(job.view(solve_queue.position(job)), status_code=202)


def _job_for(job_id: str, user: store.User) -> jobs.Job:
    job = solve_queue.get(job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(404, "that generation is no longer known here -- "
                                 "the server may have restarted; generate again")
    return job


@api.get("/api/jobs/{job_id}")
def job_status(job_id: str, user: store.User = Depends(require_admin)) -> dict[str, Any]:
    job = _job_for(job_id, user)
    return job.view(solve_queue.position(job))


@api.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str, user: store.User = Depends(require_admin)) -> dict[str, Any]:
    """Stop searching.  A timetable already found is kept, as if time ran out."""
    job = _job_for(job_id, user)
    solve_queue.cancel(job)
    return job.view(solve_queue.position(job))


def _search(inst: Instance, raw: dict[str, Any], entries, shared: dict[str, Any],
            time_limit: float, seed: int, stop: threading.Event,
            user_id: int | None) -> dict[str, Any]:
    """The search itself, run by the queue; returns what the page shows."""
    sol = TimetableModel(inst, baseline=entries).solve(
        time_limit=time_limit, seed=seed, workers=solver_workers(), stop=stop)
    why = None
    if not sol.ok and sol.status == "INFEASIBLE" and not stop.is_set():
        why = explain(inst, baseline=entries, time_limit=min(60.0, time_limit))

    if not sol.ok:
        return {
            "ok": False,
            "stage": "search",
            "status": "CANCELLED" if stop.is_set() and sol.status == "UNKNOWN" else sol.status,
            "wall_time": round(sol.wall_time, 2),
            "problems": [],
            # the rules that cannot all hold, when the solver could pin them down
            "conflict": why,
            "instance": _instance_payload(inst),
            "elsewhere": shared,
            "college": college_check(inst),
        }

    violations = verify.verify(inst, sol, baseline=entries)
    penalties, total = _penalty_payload(inst, sol)
    locked = {(e.group, e.course, e.day, e.period) for e in entries or [] if e.locked}
    rid = _remember(inst, sol, locked, raw=raw, user_id=user_id)

    changes = None
    old_slot: set = set()
    old_room: dict = {}
    if entries:
        changes = baseline_mod.diff(inst, entries, sol.meetings)
        usable, _ = baseline_mod.split(inst, entries)
        old_slot = {(e.group, e.course, e.day, e.period) for e in usable}
        old_room = {(e.group, e.course, e.section, e.day, e.period): e.room for e in usable}
    n_sections = {c.uid: len(c.sections) for c in inst.courses}

    def changed(mt) -> bool:
        if not entries:
            return False
        if (mt.group, mt.course, mt.day, mt.period) not in old_slot:
            return True
        was = old_room.get((mt.group, mt.course, mt.section, mt.day, mt.period))
        return bool(was) and was != mt.room

    return {
        "ok": True,
        "stage": "solved",
        "id": rid,
        "status": sol.status,
        "optimal": sol.status == "OPTIMAL",
        "wall_time": round(sol.wall_time, 2),
        "objective": sol.objective,
        "best_bound": sol.best_bound,
        # Non-empty means the solver returned something the independent
        # checker rejects -- a bug in the model, surfaced rather than hidden.
        "violations": violations,
        "penalties": penalties,
        "total_cost": total,
        "changes": changes,
        "elsewhere": shared,
        "college": college_check(inst),
        "instance": _instance_payload(inst),
        "meetings": [
            {
                "group": mt.group,
                "course": mt.course,
                "title": mt.title,
                "kind": mt.kind,
                "day": mt.day,
                "period": mt.period,
                "batch": mt.section + 1,
                "batches": n_sections[f"{mt.group}:{mt.course}"],
                "staff": [inst.staff[s].name for s in mt.staff],
                "room": mt.room,
                "locked": (mt.group, mt.course, mt.day, mt.period) in locked,
                "changed": changed(mt),
            }
            for mt in sol.meetings
        ],
    }



# --------------------------------------------------------------------------- #
# Exports -- the same report writers the CLI calls
# --------------------------------------------------------------------------- #


def _lookup(result_id: str, user: store.User | None = None) -> tuple[Instance, Solution, set]:
    """A generated timetable, from memory or rebuilt from its saved draft.

    With `user`, one from a department they do not look after is refused.

    Rebuilt against the other departments' live timetables of *now*; publish
    re-checks against them anyway, so a draft that has since been overtaken
    is refused there with the reason, not silently published.
    """
    got = _results.get(result_id)
    if got:
        if user is not None:
            accounts.check_department(user, got[0].department)
        return got
    draft = store.get_draft(result_id)
    if draft is None:
        raise HTTPException(
            404, "that timetable is no longer kept (drafts are kept for "
                 f"{store.DRAFT_DAYS} days) -- generate it again"
        )
    try:
        inst = data_mod.from_dict(draft["setup"])
    except (InstanceError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(409, f"that draft can no longer be read: {exc}") from exc
    if user is not None:
        accounts.check_department(user, inst.department)
    inst, _ = with_others(inst)
    sol = Solution(status="FEASIBLE",
                   meetings=[Meeting(**{**m, "staff": tuple(m["staff"])})
                             for m in draft["meetings"]])
    locked = {tuple(k) for k in draft["locked"]}
    _cache(result_id, (inst, sol, locked))
    return inst, sol, locked


def _render(result_id: str, suffix: str, writer, user: store.User) -> str:
    inst, sol, locked = _lookup(result_id, user)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"timetable{suffix}"
        if writer is report.to_csv:
            writer(inst, sol, path, locked=locked)
        else:
            writer(inst, sol, path)
        return path.read_text(encoding='utf-8')


@api.get("/api/result/{result_id}/timetable.csv")
def export_csv(result_id: str, user: store.User = Depends(require_admin)) -> Response:
    text = _render(result_id, ".csv", report.to_csv, user)
    return Response(
        text,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="timetable.csv"'},
    )


@api.get("/api/result/{result_id}/timetable.html")
def export_html(result_id: str, download: bool = False,
                user: store.User = Depends(require_admin)) -> Response:
    """The standalone HTML export.

    ``?download=0`` (the default) returns it inline so the page can show it in
    an iframe -- that is the preview; ``?download=1`` attaches it.
    """
    text = _render(result_id, ".html", report.to_html, user)
    headers = (
        {"Content-Disposition": 'attachment; filename="timetable.html"'}
        if download
        else {}
    )
    return Response(text, media_type="text/html", headers=headers)


# --------------------------------------------------------------------------- #
# Pages, and the guards around every request
# --------------------------------------------------------------------------- #

app.include_router(api)
app.include_router(college)
app.include_router(accounts.auth)
app.include_router(accounts.users)
app.include_router(publish.admin)
app.include_router(publish.portal)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


# The pages carry their own inline <script> and <style>, so those are allowed;
# everything else (scripts, frames, form targets, connections) is this site only.
CSP = ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
       "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "connect-src 'self'; frame-ancestors 'self'; base-uri 'self'; form-action 'self'")


def _hostpart(url: str) -> str:
    return url.split("://", 1)[-1].split("/", 1)[0]


def cross_site(headers) -> bool:
    """Whether a state-changing request came from another site's page.

    The session cookie is SameSite=Lax already; this is the second lock.  A
    browser sends ``Origin`` on a cross-site POST; failing that, ``Referer``
    or ``Sec-Fetch-Site`` says where it came from.  A request with none of the
    three is not from a browser page (the CLI, tests, curl) and carries no
    ambient cookie an attacker could ride on.
    """
    host = headers.get("host", "")
    origin = headers.get("origin")
    if origin and origin != "null":
        return _hostpart(origin) != host
    if origin == "null":
        return True
    referer = headers.get("referer")
    if referer:
        return _hostpart(referer) != host
    site = headers.get("sec-fetch-site")
    return bool(site) and site not in ("same-origin", "none")


@app.middleware("http")
async def same_origin(request: Request, call_next):
    if request.method in _UNSAFE:
        if cross_site(request.headers):
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        try:
            length = int(request.headers.get("content-length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY_BYTES:
            return JSONResponse(
                {"detail": f"that is too large to send in one go (the limit is "
                           f"{MAX_BODY_BYTES // (1024 * 1024)} MB)"}, status_code=413)
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault("Content-Security-Policy", CSP)
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    elif request.url.path.startswith("/static/"):
        # revalidate (cheap, ETag) so an upgrade is never half old CSS/JS
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


def _page(name: str) -> FileResponse:
    return FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})


def _who(request: Request) -> store.User | None:
    user = store.session_user(request.cookies.get(accounts.COOKIE))
    return None if user is None or user.must_change else user


def _gate(request: Request, page: str, *roles: str) -> Response:
    user = _who(request)
    if user is None:
        return RedirectResponse(f"/login?next={request.url.path}", status_code=303)
    if roles and user.role not in roles:
        return RedirectResponse(accounts.home_for(user), status_code=303)
    return _page(page)


@app.get("/", include_in_schema=False)
def root(request: Request) -> Response:
    return RedirectResponse(accounts.home_for(_who(request)), status_code=303)


@app.get("/login", include_in_schema=False)
def login_page() -> FileResponse:
    return _page("login.html")


@app.get("/admin", include_in_schema=False)
def admin_builder(request: Request) -> Response:
    return _gate(request, "index.html", "admin")


@app.get("/admin/published", include_in_schema=False)
def admin_published(request: Request) -> Response:
    return _gate(request, "published.html", "admin")


@app.get("/admin/people", include_in_schema=False)
def admin_people(request: Request) -> Response:
    return _gate(request, "people.html", "admin")


@app.get("/admin/college", include_in_schema=False)
def admin_college(request: Request) -> Response:
    return _gate(request, "college.html", "admin")


@app.get("/my", include_in_schema=False)
def my_page(request: Request) -> Response:
    return _gate(request, "portal.html")


@app.get("/healthz", include_in_schema=False)
def health() -> dict[str, Any]:
    store.count_users()          # proves the database opens
    return {"ok": True, "version": __version__}


class AlreadyRunning(RuntimeError):
    pass


def hold_server_lock() -> Any:
    """Take the one-server lock on the state directory, or raise AlreadyRunning.

    Exactly one process may serve a database: going live is serialised by a
    lock inside the process, and solves are counted per process.  The lock is
    released by the OS when the process exits, however it exits.
    """
    import fcntl

    state = settings.get().state_dir
    state.mkdir(parents=True, exist_ok=True)
    fh = open(state / "server.lock", "a+")  # noqa: SIM115 -- held open for the process's life
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise AlreadyRunning(
            f"another copy of the site is already running on {state} -- "
            f"run exactly one (stop the other first)") from None
    fh.seek(0)
    fh.truncate()
    fh.write(str(os.getpid()))
    fh.flush()
    return fh


def trusted_proxies() -> str:
    """Addresses whose X-Forwarded-For is believed (TTGEN_TRUSTED_PROXIES).

    Default: only a proxy on this machine.  Trusting every address lets anyone
    who can reach the port directly claim any IP and dodge the sign-in brake.
    """
    return os.environ.get("TTGEN_TRUSTED_PROXIES", "").strip() or "127.0.0.1"


def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False,
          proxy: bool = False, lock: Any = None) -> None:
    import uvicorn

    lock = lock or hold_server_lock()  # held for the life of the process
    # One worker on purpose: see hold_server_lock.
    uvicorn.run(
        "ttgen.web:app" if reload else app, host=host, port=port, reload=reload,
        proxy_headers=proxy, forwarded_allow_ips=trusted_proxies() if proxy else None,
    )
