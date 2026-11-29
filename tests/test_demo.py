"""The demo college: invented departments that load, and a seed that fills an empty site."""

from __future__ import annotations

from pathlib import Path

import pytest

from ttgen import demo, preflight, store
from ttgen.data import from_dict

DATA = Path(__file__).resolve().parents[1] / "data"


@pytest.mark.parametrize("dept", list(demo.setups()))
def test_each_invented_department_loads_and_is_not_impossible(dept):
    inst = from_dict(demo.build(dept))
    assert len(inst.groups) == 4 and inst.department == dept
    assert preflight.check(inst) == []


@pytest.mark.parametrize("dept", list(demo.setups()))
def test_the_bundled_files_match_the_builder(dept):
    # Regenerate with `tt demo --write-setups` after changing demo.py.
    assert demo.setup_path(DATA, dept).read_text(encoding="utf-8") == demo.setup_text(dept)


def test_departments_share_teachers_and_labs_under_one_id():
    cse, civil = demo.build("CSE"), demo.build("CIVIL")
    shared = {s["id"] for s in cse["staff"]} & {s["id"] for s in civil["staff"]}
    assert shared and all("_DEMO_" in s for s in shared)
    assert {"PHY_LAB_1", "K502"} <= {r["id"] for r in cse["rooms"]}
    ids = [g["id"] for d in demo.setups().values() for g in d["groups"]]
    assert len(ids) == len(set(ids)) == 24          # class ids are unique college-wide


def test_seed_fills_an_empty_site_and_refuses_a_used_one(tmp_path, monkeypatch):
    monkeypatch.setenv("TTGEN_STATE_DIR", str(tmp_path / "state"))
    store._ready.clear()
    got = demo.seed(DATA / "amcs_sem2.yaml", time_limit=15, password="demo-pass-123",
                    only=["CSE"])
    assert [p["department"] for p in got["published"]] == ["CSE"]
    live = store.live_publications()
    assert len(live) == 1 and live[0]["department"] == "CSE"
    # the college hold (FRI 16:20-17:10) is kept empty
    assert not [m for m in live[0]["payload"]["meetings"] if (m["day"], m["period"]) == ("FRI", 8)]
    roles = [u.role for u in store.list_users()]
    assert roles.count("admin") == 2 and roles.count("student") == 12 and "teacher" in roles
    assert store.authenticate("principal", "demo-pass-123").is_college_admin
    assert store.authenticate("cse.office", "demo-pass-123").department == "CSE"
    assert got["logins_file"].is_file() and store.list_holds() and store.list_college_staff()
    with pytest.raises(demo.DemoError, match="empty"):
        demo.seed(DATA / "amcs_sem2.yaml", only=["CSE"])
