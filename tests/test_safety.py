"""Guards for a live site with several administrators working at once."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import yaml
from conftest import Client, make_account

from ttgen import jobs, web

DEMO = Path(__file__).resolve().parents[1] / "data" / "tiny_demo.yaml"


def _admin(server) -> Client:
    admin = Client(server)
    admin.post("/api/auth/setup", {"username": "office", "name": "Office",
                                   "password": "a-good-passphrase"})
    admin.login("office", "a-good-passphrase")
    return admin


def test_two_clashing_departments_published_at_once_only_one_goes_live(server):
    admin = _admin(server)
    results = []
    for dept in ("Dept A", "Dept B"):
        raw = yaml.safe_load(DEMO.read_text())
        raw["department"] = dept          # same class ids: they can never both be live
        st, sol, _ = admin.solve({"instance": raw, "time": 5})
        assert st == 200 and sol["ok"], sol
        results.append(sol["id"])

    start, codes = threading.Barrier(2), []

    def go(rid):
        start.wait()
        codes.append(admin.post("/api/publications", {"result_id": rid, "title": "x"})[0])

    threads = [threading.Thread(target=go, args=(rid,)) for rid in results]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [200, 409], codes
    live = [p for p in admin.get("/api/publications")[1]["publications"] if p["current"]]
    assert len(live) == 1


def test_generating_waits_in_line_and_only_a_full_line_is_refused(server, monkeypatch):
    admin = _admin(server)
    raw = yaml.safe_load(DEMO.read_text())
    line = jobs.Queue(workers=1, capacity=1)
    monkeypatch.setattr(web, "solve_queue", line)
    gate = threading.Event()
    hold = lambda stop: (gate.wait(10), {"ok": True})[1]      # someone else's search
    line.submit(hold, user_id=None, department="x", time_limit=5)
    st, d, _ = admin.post("/api/solve", {"instance": raw, "time": 5})
    assert st == 202 and d["state"] == "queued" and d["position"] == 1, d
    st, d2, _ = admin.post("/api/solve", {"instance": raw, "time": 5})
    assert st == 429 and "try again" in d2["detail"]
    gate.set()
    for _ in range(100):
        st, got, _ = admin.get(f"/api/jobs/{d['job']}")
        if got["state"] == "done":
            break
        time.sleep(0.1)
    assert got["state"] == "done" and got["result"]["ok"], got


def test_a_generation_can_be_stopped(server):
    admin = _admin(server)
    raw = yaml.safe_load((DEMO.parent / "amcs_sem2.yaml").read_text())
    st, d, _ = admin.post("/api/solve", {"instance": raw, "time": 120})
    assert st == 202, d
    time.sleep(1)
    started = time.monotonic()
    admin.post(f"/api/jobs/{d['job']}/cancel")
    for _ in range(300):
        st, got, _ = admin.get(f"/api/jobs/{d['job']}")
        if got["state"] in ("done", "cancelled"):
            break
        time.sleep(0.1)
    assert got["state"] in ("done", "cancelled")
    assert time.monotonic() - started < 15


def test_another_admin_cannot_read_someone_elses_job(server):
    admin = _admin(server)
    raw = yaml.safe_load(DEMO.read_text())
    st, d, _ = admin.post("/api/solve", {"instance": raw, "time": 5})
    assert st == 202
    other = make_account(server, admin, "second.office")
    assert other.get(f"/api/jobs/{d['job']}")[0] == 404
    assert other.post(f"/api/jobs/{d['job']}/cancel")[0] == 404
    assert admin.get(f"/api/jobs/{d['job']}")[0] == 200


def test_a_draft_survives_a_restart_and_can_still_be_published(server):
    admin = _admin(server)
    raw = yaml.safe_load(DEMO.read_text())
    raw["department"] = "Restart Dept"
    raw["groups"] = [{**g, "id": g["id"] + "_R"} for g in raw["groups"]]
    for c in raw["courses"]:
        c["group"] = c["group"] + "_R"
    st, sol, _ = admin.solve({"instance": raw, "time": 5})
    assert st == 200 and sol["ok"], sol
    web._results.clear()                 # what a restart does to memory
    st, csv, _ = admin.get(f"/api/result/{sol['id']}/timetable.csv")
    assert st == 200 and "course" in csv.lower()
    web._results.clear()
    st, d, _ = admin.post("/api/publications", {"result_id": sol["id"], "title": "after restart"})
    assert st == 200, d


def test_an_oversized_upload_is_refused_before_it_is_read(server, monkeypatch):
    admin = _admin(server)
    monkeypatch.setattr(web, "MAX_BODY_BYTES", 1000)
    st, d, _ = admin.post("/api/parse", {"yaml": "x" * 5000})
    assert st == 413 and "too large" in d["detail"]


def test_a_cross_site_post_is_refused(server):
    admin = _admin(server)
    st, _, _ = admin.post("/api/publications/withdraw", {"department": "x"},
                          headers={"Origin": "https://evil.example"})
    assert st == 403
    st, _, hdrs = admin.get("/api/auth/me")
    assert "frame-ancestors 'self'" in hdrs["Content-Security-Policy"]
