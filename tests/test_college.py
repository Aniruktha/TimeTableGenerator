"""The college list of teachers and rooms: one id per person and room, college-wide."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import Client, make_account

from ttgen.college import check, name_key
from ttgen.data import from_dict

DATA = Path(__file__).resolve().parents[1] / "data"


@pytest.mark.parametrize("a, b", [
    ("Dr. Suganthi S.D.", "SUGANTHI S D"),
    ("S D Suganthi", "Suganthi SD"),
    ("Prof. Janani K", "janani k"),
])
def test_one_person_written_several_ways_is_one_name(a, b):
    assert name_key(a) == name_key(b)


def test_different_people_stay_different():
    assert name_key("Janani K") != name_key("Janani R")
    assert name_key("Uma") != name_key("U M A")


def _demo():
    return from_dict(yaml.safe_load((DATA / "tiny_demo.yaml").read_text()))


def test_nothing_is_reported_while_the_college_has_no_list():
    found = check(_demo(), [], [])
    assert found == {"warnings": [], "unknown_staff": [], "unknown_rooms": [], "listed": False}


def test_a_teacher_typed_under_another_id_is_pointed_at_the_right_one():
    inst = _demo()
    sid, member = next(iter(inst.staff.items()))
    listed = [{"id": "THE_REAL_ID", "name": "Dr. " + member.name.upper(), "kind": "internal",
               "department": "", "active": True}]
    found = check(inst, listed, [])
    assert sid in found["unknown_staff"]
    assert any("THE_REAL_ID" in w and "looks like" in w for w in found["warnings"]), found


def test_a_room_with_different_punctuation_is_matched():
    inst = _demo()
    rid = next(iter(inst.rooms))
    listed = [{"id": rid.lower() + "-", "kind": "classroom", "capacity": 60, "building": "",
               "facilities": [], "active": True}]
    found = check(inst, [], listed)
    assert any("looks like" in w for w in found["warnings"]), found


@pytest.fixture(scope="module")
def boss(server):
    c = Client(server)
    c.post("/api/auth/setup", {"username": "principal", "name": "Principal",
                               "password": "a-good-passphrase"})
    c.login("principal", "a-good-passphrase")
    c.post("/api/college/departments", {"code": "AMCS", "name": "AMCS"})
    return c


def test_college_admin_keeps_the_list_and_bad_rows_are_reported(boss):
    st, d, _ = boss.post("/api/college/staff", {"rows": [
        {"id": "JANANI_K", "name": "Janani K", "kind": "regular", "department": "AMCS"},
        {"id": "bad id!", "name": "Nobody"},
        {"id": "X1", "name": "X", "department": "NOPE"},
    ]})
    assert st == 200 and d["saved"] == 1, d
    assert [f["row"] for f in d["failed"]] == [2, 3]
    staff = boss.get("/api/college/staff")[1]["staff"]
    assert staff == [{"id": "JANANI_K", "name": "Janani K", "kind": "internal",
                      "department": "AMCS", "active": True}]
    st, d, _ = boss.post("/api/college/rooms", {"rows": [{"id": "M201", "capacity": 70}]})
    assert st == 200 and d["saved"] == 1


def test_department_admin_reads_the_list_but_cannot_change_it(server, boss):
    dept = make_account(server, boss, "amcs.office")
    me = next(u for u in boss.get("/api/users")[1]["users"] if u["username"] == "amcs.office")
    boss.call("PATCH", f"/api/users/{me['id']}", {"department": "AMCS"})
    assert dept.get("/api/college/staff")[0] == 200
    assert dept.post("/api/college/staff", {"rows": [{"id": "Z", "name": "Z"}]})[0] == 403


def test_inspect_reports_teachers_missing_from_the_list(boss):
    raw = yaml.safe_load((DATA / "tiny_demo.yaml").read_text())
    st, d, _ = boss.post("/api/inspect", {"instance": raw})
    assert st == 200 and d["college"]["listed"]
    assert d["college"]["unknown_staff"], d["college"]


def test_publishing_can_require_everyone_on_the_list(boss, monkeypatch):
    raw = yaml.safe_load((DATA / "tiny_demo.yaml").read_text())
    raw["department"] = "AMCS"
    st, sol, _ = boss.solve({"instance": raw, "time": 5})
    assert st == 200 and sol["ok"]
    monkeypatch.setenv("TTGEN_REQUIRE_COLLEGE_LIST", "1")
    st, d, _ = boss.post("/api/publications", {"result_id": sol["id"], "title": "x"})
    assert st == 400 and "college list" in d["detail"]
    monkeypatch.delenv("TTGEN_REQUIRE_COLLEGE_LIST")


def test_a_login_cannot_point_at_nobody(boss):
    st, d, _ = boss.post("/api/users", {"username": "ghost", "role": "teacher",
                                        "staff_id": "NOT_A_TEACHER"})
    assert st == 400 and "no teacher" in d["detail"]
    st, d, _ = boss.post("/api/users", {"username": "janani.k", "role": "teacher",
                                        "staff_id": "JANANI_K"})
    assert st == 200, d                       # on the college list, nothing live needed
    st, d, _ = boss.post("/api/users", {"username": "s1", "role": "student",
                                        "group_id": "NO_SUCH_CLASS"})
    assert st == 400 and "no class" in d["detail"]
