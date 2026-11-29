"""Shared helpers: a real server per test module, and a cookie-jar client."""

from __future__ import annotations

import http.cookiejar
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest
import uvicorn

from ttgen import accounts


class Client:
    def __init__(self, base: str):
        self.base = base
        self.jar = http.cookiejar.CookieJar()

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None

        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar), NoRedirect
        )

    def call(self, method: str, path: str, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with self.opener.open(req) as r:
                raw, status, hdrs = r.read(), r.status, r.headers
        except urllib.error.HTTPError as e:
            raw, status, hdrs = e.read(), e.code, e.headers
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = raw.decode(errors="replace")
        return status, payload, hdrs

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.call("POST", path, {} if body is None else body, **kw)

    def solve(self, body, timeout=120):
        """POST /api/solve and, if it became a background job, wait for its answer."""
        st, d, hdrs = self.post("/api/solve", body)
        if st != 202:
            return st, d, hdrs
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            st, d, hdrs = self.get(f"/api/jobs/{d['job']}")
            if st != 200:
                return st, d, hdrs
            if d["state"] == "done":
                return 200, d["result"], hdrs
            if d["state"] in ("failed", "cancelled"):
                return 500, d, hdrs
            time.sleep(0.1)
        raise AssertionError("generation did not finish in time")

    def login(self, username, password):
        st, d, _ = self.post("/api/auth/login", {"username": username, "password": password})
        assert st == 200, d
        return d["user"]


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    state = tmp_path_factory.mktemp("state")
    mp = pytest.MonkeyPatch()
    mp.setenv("TTGEN_STATE_DIR", str(state))
    mp.setenv("TTGEN_SAVED_DIR", str(state / "saved"))
    from ttgen.web import app

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    t.join(timeout=5)
    mp.undo()


@pytest.fixture(autouse=True)
def _no_throttle():
    accounts.reset_throttle()


def make_account(server: str, admin: Client, username: str, role: str = "admin",
                 **link) -> Client:
    """Create an account through the API and return a client signed in as it,
    past the first-sign-in password change."""
    st, d, _ = admin.post("/api/users", {"username": username, "name": username.title(),
                                         "role": role, **link})
    assert st == 200, d
    who = Client(server)
    who.login(username, d["password"])
    st, d2, _ = who.post("/api/auth/password", {"current": d["password"],
                                                "new": "another-good-passphrase"})
    assert st == 200, d2
    return who
