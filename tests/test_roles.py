"""Department administrators work on their own department; college administrators on all."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import Client, make_account

DATA = Path(__file__).resolve().parents[1] / "data"


def _setup(dept: str, suffix: str) -> dict:
    """The tiny demo, renamed so two departments can both be live."""
    raw = yaml.safe_load((DATA / "tiny_demo.yaml").read_text())
    raw["department"] = dept
    raw["groups"] = [{**g, "id": g["id"] + suffix} for g in raw["groups"]]
    for c in raw["courses"]:
        c["group"] = c["group"] + suffix
    # no shared teachers or rooms: departments must not collide in these tests
    ids = {s["id"]: s["id"] + suffix for s in raw["staff"]}
    raw["staff"] = [{**s, "id": ids[s["id"]]} for s in raw["staff"]]
    for c in raw["courses"]:
        for sec in c.get("sections") or []:
            sec["staff"] = [ids[x] for x in sec.get("staff", [])]
    rooms = {r["id"]: r["id"] + suffix for r in raw["rooms"]}
    raw["rooms"] = [{**r, "id": rooms[r["id"]]} for r in raw["rooms"]]
    for g in raw["groups"]:
        if g.get("home_room"):
            g["home_room"] = rooms[g["home_room"]]
    return raw


@pytest.fixture(scope="module")
def college(server):
    """A college admin, two departments with a live timetable each, and an AMCS admin."""
    boss = Client(server)
    boss.post("/api/auth/setup", {"username": "principal", "name": "Principal",
                                  "password": "a-good-passphrase"})
    boss.login("principal", "a-good-passphrase")
    for code in ("AMCS", "CSE"):
        st, d, _ = boss.post("/api/college/departments", {"code": code, "name": code})
        assert st == 200, d
    pubs = {}
    for code, suffix in (("AMCS", "_A"), ("CSE", "_C")):
        st, sol, _ = boss.solve({"instance": _setup(code, suffix), "time": 5})
        assert st == 200 and sol["ok"], sol
        st, d, _ = boss.post("/api/publications", {"result_id": sol["id"], "title": code})
        assert st == 200, d
        pubs[code] = d["publication"]["id"]
    st, d, _ = boss.post("/api/users", {"username": "amcs.office", "name": "AMCS Office",
                                        "role": "admin", "department": "AMCS"})
    assert st == 200, d
    amcs = Client(server)
    amcs.login("amcs.office", d["password"])
    amcs.post("/api/auth/password", {"current": d["password"], "new": "another-good-passphrase"})
    return {"boss": boss, "amcs": amcs, "pubs": pubs, "server": server}


def test_department_admin_sees_only_their_own_versions(college):
    st, d, _ = college["amcs"].get("/api/publications")
    assert st == 200
    assert {p["department"] for p in d["publications"]} == {"AMCS"}
    st, d, _ = college["boss"].get("/api/publications")
    assert {p["department"] for p in d["publications"]} == {"AMCS", "CSE"}


def test_department_admin_cannot_touch_another_departments_versions(college):
    amcs, cse = college["amcs"], college["pubs"]["CSE"]
    for method, path in [("GET", f"/api/publications/{cse}/setup"),
                         ("GET", f"/api/publications/{cse}/timetable.csv"),
                         ("POST", f"/api/publications/{cse}/live"),
                         ("DELETE", f"/api/publications/{cse}")]:
        st, d, _ = amcs.call(method, path, {} if method == "POST" else None)
        assert st == 403, (path, st, d)
    st, _, _ = amcs.post("/api/publications/withdraw", {"department": "CSE"})
    assert st == 403
    live = [p for p in college["boss"].get("/api/publications")[1]["publications"] if p["current"]]
    assert {p["department"] for p in live} == {"AMCS", "CSE"}


def test_department_admin_generates_only_for_their_department(college):
    amcs = college["amcs"]
    st, _, _ = amcs.post("/api/solve", {"instance": _setup("CSE", "_X"), "time": 5})
    assert st == 403
    blank = _setup("", "_Y")                  # a blank department becomes their own
    st, sol, _ = amcs.solve({"instance": blank, "time": 5})
    assert st == 200 and sol["ok"] and sol["instance"]["department"] == "AMCS"


def test_drafts_of_another_department_are_out_of_reach(college):
    boss, amcs = college["boss"], college["amcs"]
    st, sol, _ = boss.solve({"instance": _setup("CSE", "_D"), "time": 5})
    assert st == 200
    assert amcs.get(f"/api/result/{sol['id']}/timetable.csv")[0] == 403
    st, _, _ = amcs.post("/api/publications", {"result_id": sol["id"], "title": "sneaky"})
    assert st == 403


def test_two_departments_can_save_setups_with_the_same_title(college):
    boss, amcs = college["boss"], college["amcs"]
    st, a, _ = amcs.post("/api/saved", {"instance": _setup("AMCS", "_S"), "title": "Semester 2"})
    assert st == 200, a
    st, c, _ = boss.post("/api/saved", {"instance": _setup("CSE", "_S"), "title": "Semester 2"})
    assert st == 200 and not c["replaced"] and c["id"] != a["id"]
    mine = amcs.get("/api/saved")[1]["saved"]
    assert {s["department"] for s in mine} == {"AMCS"}
    assert amcs.get(f"/api/saved/{c['id']}")[0] == 403
    assert amcs.call("DELETE", f"/api/saved/{c['id']}")[0] == 403


def test_a_stale_save_is_refused_not_overwritten(college):
    amcs = college["amcs"]
    st, first, _ = amcs.post("/api/saved", {"instance": _setup("AMCS", "_V"), "title": "Draft V"})
    v = first["version"]
    st, _, _ = amcs.post("/api/saved", {"instance": _setup("AMCS", "_V"), "title": "Draft V",
                                        "version": v})
    assert st == 200                                  # the opener saves: fine
    st, d, _ = amcs.post("/api/saved", {"instance": _setup("AMCS", "_V"), "title": "Draft V",
                                        "version": v})
    assert st == 409 and "after you opened it" in d["detail"]


def test_department_admin_manages_only_their_own_people(college):
    boss, amcs = college["boss"], college["amcs"]
    st, d, _ = amcs.post("/api/users", {"username": "s.amcs", "role": "student",
                                        "group_id": "MSC-DEMO_A"})
    assert st == 200 and d["user"]["department"] == "AMCS"
    st, d, _ = boss.post("/api/users", {"username": "s.cse", "role": "student",
                                        "group_id": "MSC-DEMO_C"})
    assert st == 200 and d["user"]["department"] == "CSE", d   # from the class's live timetable
    cse_student = d["user"]["id"]
    names = {u["username"] for u in amcs.get("/api/users")[1]["users"]}
    assert "s.amcs" in names and "s.cse" not in names and "principal" not in names
    assert amcs.post(f"/api/users/{cse_student}/reset")[0] == 403
    assert amcs.call("DELETE", f"/api/users/{cse_student}")[0] == 403
    st, d, _ = amcs.post("/api/users", {"username": "new.admin", "role": "admin"})
    assert st == 403
    principal = next(u for u in boss.get("/api/users")[1]["users"] if u["username"] == "principal")
    assert amcs.call("PATCH", f"/api/users/{principal['id']}", {"active": False})[0] == 403
    assert amcs.get("/api/college/departments")[1]["mine"] == "AMCS"
    assert amcs.post("/api/college/departments", {"code": "NEW"})[0] == 403


def test_the_last_college_admin_cannot_be_turned_into_a_department_admin(college):
    boss = college["boss"]
    other = make_account(college["server"], boss, "deputy")
    deputy = next(u for u in boss.get("/api/users")[1]["users"] if u["username"] == "deputy")
    st, d, _ = boss.call("PATCH", f"/api/users/{deputy['id']}", {"department": "AMCS"})
    assert st == 200 and d["user"]["department"] == "AMCS"
    # now only the principal is a college administrator
    principal = next(u for u in boss.get("/api/users")[1]["users"] if u["username"] == "principal")
    st, d, _ = other.call("PATCH", f"/api/users/{principal['id']}", {"active": False})
    assert st == 403


def test_a_college_hold_is_kept_empty_by_every_department(college):
    boss = college["boss"]
    st, d, _ = boss.post("/api/college/holds", {"day": "MON", "start": "08:30", "end": "10:10",
                                                "label": "Assembly"})
    assert st == 200, d
    try:
        st, sol, _ = boss.solve({"instance": _setup("AMCS", "_H"), "time": 5})
        assert st == 200 and sol["ok"], sol
        assert not [m for m in sol["meetings"] if m["day"] == "MON" and m["period"] in (1, 2)]
        assert sol["elsewhere"]["held"] == ["MON P1", "MON P2"]
    finally:
        boss.call("DELETE", f"/api/college/holds/{d['hold']['id']}")


def test_changes_are_recorded_and_each_department_sees_its_own(college):
    boss, amcs = college["boss"], college["amcs"]
    everything = boss.get("/api/college/activity")[1]["activity"]
    actions = {(a["action"], a["department"]) for a in everything}
    assert ("published", "AMCS") in actions and ("published", "CSE") in actions
    assert any(a["action"] == "saved department" for a in everything)
    mine = amcs.get("/api/college/activity")[1]["activity"]
    assert mine and {a["department"] for a in mine} == {"AMCS"}
    bad = Client(college["server"])
    st, _, _ = bad.post("/api/auth/login", {"username": "amcs.office", "password": "wrong-one"})
    assert st == 401
    mine = amcs.get("/api/college/activity")[1]["activity"]
    assert mine[0]["action"] == "failed sign-in" and mine[0]["target"] == "amcs.office"
