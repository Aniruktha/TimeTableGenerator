"""What a student sees: their own lab batch and their own electives, nothing else."""

from __future__ import annotations

import pytest
from conftest import Client

SETUP = {
    "name": "Batches and electives", "department": "MATHS",
    "grid": {"days": ["MON", "TUE", "WED"],
             "periods": [{"id": 1, "start": "08:30", "end": "09:20"},
                         {"id": 2, "start": "09:20", "end": "10:10"},
                         {"id": 3, "start": "10:30", "end": "11:20"},
                         {"id": 4, "start": "11:20", "end": "12:10"}],
             "blocks": [[1, 2], [3, 4]]},
    "rooms": [{"id": "C1", "kind": "classroom", "capacity": 60},
              {"id": "C2", "kind": "classroom", "capacity": 60},
              {"id": "L1", "kind": "lab", "capacity": 30},
              {"id": "L2", "kind": "lab", "capacity": 30}],
    "staff": [{"id": s, "name": s.title()} for s in ("ANA", "BEN", "CAL", "DEV", "EVA")],
    "groups": [{"id": "M1", "name": "Maths 1", "strength": 40}],
    "courses": [
        {"code": "LAB", "group": "M1", "kind": "lab", "hours": 2,
         "sections": [{"staff": ["ANA"], "seats": 20}, {"staff": ["BEN"], "seats": 20}]},
        {"code": "EL1", "group": "M1", "hours": 2, "basket": "E", "students": 20,
         "sections": [{"staff": ["CAL"]}]},
        {"code": "EL2", "group": "M1", "hours": 2, "basket": "E", "students": 20,
         "sections": [{"staff": ["DEV"]}]},
        {"code": "CORE", "group": "M1", "hours": 2, "sections": [{"staff": ["EVA"]}]},
    ],
}


@pytest.fixture(scope="module")
def office(server):
    c = Client(server)
    c.post("/api/auth/setup", {"username": "office", "name": "Office",
                               "password": "a-good-passphrase"})
    c.login("office", "a-good-passphrase")
    st, sol, _ = c.solve({"instance": SETUP, "time": 5})
    assert st == 200 and sol["ok"], sol
    st, d, _ = c.post("/api/publications", {"result_id": sol["id"], "title": "T"})
    assert st == 200, d
    return c


def _student(server, office, username, **choices):
    st, d, _ = office.post("/api/users", {"username": username, "role": "student",
                                          "group_id": "M1", **choices})
    assert st == 200, d
    who = Client(server)
    who.login(username, d["password"])
    who.post("/api/auth/password", {"current": d["password"], "new": "another-good-passphrase"})
    return who


def _seen(client):
    st, d, _ = client.get("/api/portal")
    assert st == 200, d
    return {(m["course"], m["batch"]) for m in d["meetings"]}


def test_without_choices_a_student_sees_the_whole_class(server, office):
    seen = _seen(_student(server, office, "s.all"))
    assert {("LAB", 1), ("LAB", 2), ("EL1", 1), ("EL2", 1), ("CORE", 1)} <= seen


def test_a_student_sees_only_their_batch_and_electives(server, office):
    seen = _seen(_student(server, office, "s.mine", batch=2, electives=["el2"]))
    courses = {c for c, _ in seen}
    assert ("LAB", 2) in seen and ("LAB", 1) not in seen
    assert "EL2" in courses and "EL1" not in courses and "CORE" in courses


def test_choices_that_do_not_exist_are_refused(office):
    st, d, _ = office.post("/api/users", {"username": "s.bad", "role": "student",
                                          "group_id": "M1", "batch": 3})
    assert st == 400 and "batch 3" in d["detail"]
    st, d, _ = office.post("/api/users", {"username": "s.bad", "role": "student",
                                          "group_id": "M1", "electives": ["CORE"]})
    assert st == 400 and "not an elective" in d["detail"]


def test_choices_can_be_changed_and_cleared(server, office):
    who = _student(server, office, "s.edit", batch=1)
    uid = next(u["id"] for u in office.get("/api/users")[1]["users"] if u["username"] == "s.edit")
    st, d, _ = office.call("PATCH", f"/api/users/{uid}", {"batch": 0, "electives": ["EL1"]})
    assert st == 200 and d["user"]["batch"] is None and d["user"]["electives"] == ["EL1"]
    courses = {c for c, _ in _seen(who)}
    assert "EL1" in courses and "EL2" not in courses


def test_a_period_that_fits_nowhere_on_the_home_grid_is_still_shown():
    from ttgen.publish import _teaching

    def pub(dept, days, periods, meetings):
        return {"department": dept, "payload": {
            "instance": {"grid": {"days": days, "periods": periods}},
            "meetings": meetings}}

    week = [{"id": 1, "start": "09:00", "end": "10:00"}, {"id": 2, "start": "10:00", "end": "11:00"}]
    m = {"group": "G", "course": "C", "title": "T", "kind": "theory", "batch": 1, "batches": 1,
         "staff": ["X"], "staff_ids": ["X"], "room": "R"}
    home = pub("A", ["MON"], week, [m | {"day": "MON", "period": 1},
                                    m | {"day": "MON", "period": 2}])
    away = pub("B", ["SAT"], week, [m | {"day": "SAT", "period": 1}])
    got_home, placed, _pubs, unplaced = _teaching([home, away], "X")
    assert got_home is home and len(placed) == 2
    assert [(u["day"], u["start"], u["department"]) for u in unplaced] == [("SAT", "09:00", "B")]
