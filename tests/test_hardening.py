"""Deployment safety: request guards, one server per database, migrations, backups."""

from __future__ import annotations

import sqlite3

import pytest

from ttgen import store, web


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("TTGEN_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


@pytest.mark.parametrize("headers, refused", [
    ({"host": "tt.college.edu", "origin": "https://tt.college.edu"}, False),
    ({"host": "tt.college.edu", "origin": "https://evil.example"}, True),
    ({"host": "tt.college.edu", "origin": "null"}, True),
    ({"host": "tt.college.edu", "referer": "https://tt.college.edu/admin"}, False),
    ({"host": "tt.college.edu", "referer": "https://evil.example/x"}, True),
    ({"host": "tt.college.edu", "sec-fetch-site": "cross-site"}, True),
    ({"host": "tt.college.edu", "sec-fetch-site": "same-origin"}, False),
    ({"host": "tt.college.edu"}, False),           # curl, the CLI, the tests
])
def test_cross_site_requests_are_told_apart(headers, refused):
    assert web.cross_site(headers) is refused


def test_a_second_server_on_the_same_database_is_refused(state):
    first = web.hold_server_lock()
    try:
        with pytest.raises(web.AlreadyRunning):
            web.hold_server_lock()
    finally:
        first.close()
    web.hold_server_lock().close()      # free again once the first one stops


def test_trusted_proxies_default_to_this_machine(monkeypatch):
    monkeypatch.delenv("TTGEN_TRUSTED_PROXIES", raising=False)
    assert web.trusted_proxies() == "127.0.0.1"
    monkeypatch.setenv("TTGEN_TRUSTED_PROXIES", "10.0.0.0/8")
    assert web.trusted_proxies() == "10.0.0.0/8"


def test_an_old_database_is_migrated_in_place(state):
    state.mkdir(parents=True)
    old = sqlite3.connect(state / "ttgen.db")
    # a 1.0 database: no department column, two live versions
    old.executescript("""
        CREATE TABLE publications (id INTEGER PRIMARY KEY, title TEXT NOT NULL,
          note TEXT NOT NULL DEFAULT '', published_at INTEGER NOT NULL,
          published_by TEXT NOT NULL, current INTEGER NOT NULL DEFAULT 0,
          payload TEXT NOT NULL, setup TEXT, csv TEXT NOT NULL, html TEXT NOT NULL);
        INSERT INTO publications VALUES (1,'a','',1,'x',1,'{}',NULL,'','');
        INSERT INTO publications VALUES (2,'b','',2,'x',1,'{}',NULL,'','');
    """)
    old.commit()
    old.close()
    store._ready.clear()
    assert store.schema_version() == len(store.MIGRATIONS)
    live = [p for p in store.list_publications() if p["current"]]
    assert [p["id"] for p in live] == [2] and live[0]["department"] == ""
    # and the database now refuses a second live version itself
    with pytest.raises(sqlite3.IntegrityError), store.connect() as con:
        con.execute("UPDATE publications SET current = 1 WHERE id = 1")


def test_backup_is_a_whole_database_and_old_copies_are_pruned(state, tmp_path):
    store._ready.clear()
    store.create_user("office", "Office", "admin", "a-good-passphrase")
    dest = tmp_path / "copies"
    made = [store.backup(dest, keep=2) for _ in range(3)]
    assert sorted(dest.glob("*.db")) == sorted(made[1:])
    copy = sqlite3.connect(made[-1])
    assert copy.execute("SELECT username FROM users").fetchall() == [("office",)]
    copy.close()


def test_setups_saved_as_files_are_imported_once(state, tmp_path, monkeypatch):
    saved = tmp_path / "saved"
    saved.mkdir()
    (saved / "semester-2.yaml").write_text("name: Semester 2\ndepartment: AMCS\nrooms: []\n")
    (saved / "broken.yaml").write_text(": : not yaml [")
    monkeypatch.setenv("TTGEN_SAVED_DIR", str(saved))
    store._ready.clear()
    setups = store.list_setups()
    assert [(x["title"], x["department"], x["updated_by"]) for x in setups] == \
        [("Semester 2", "AMCS", "imported")]
    assert [d["code"] for d in store.list_departments()] == ["AMCS"]
    assert (saved / "semester-2.yaml").exists()       # the files are left alone
