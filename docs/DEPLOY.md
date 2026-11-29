# Deploying Timetable

One process serves everything: the pages, the API, and the solver. Its whole
state is one SQLite file under `TTGEN_HOME`.

## What the server needs

- Linux x86-64 or arm64 with **4+ cores** and **4 GB RAM**. CP-SAT uses every
  core while generating. A department-sized solve takes 1–3 minutes; reading
  timetables costs almost nothing.
- Python 3.12 with [uv](https://docs.astral.sh/uv/), **or** Docker.
- HTTPS in front of it before students use it: the college's reverse proxy,
  nginx, or Caddy.

## Option A: Docker

```bash
cp .env.example .env          # set TTGEN_ORG_NAME; optionally the first admin
docker compose up -d --build
docker compose logs -f        # "Timetable 1.0.0 on http://localhost:8000"
```

The container's port is published on `127.0.0.1` only, so the HTTPS proxy on
the same machine is the only way in. Keep it that way: the app believes the
proxy's `X-Forwarded-For`, and a port open to everyone would let anyone claim
any address.

Data lives in the `timetable-data` volume (`/var/lib/timetable` inside the
container). Upgrading means `git pull && docker compose up -d --build`; the
volume carries over.

## Option B: directly with uv

```bash
uv sync --no-dev
export TTGEN_HOME=/var/lib/timetable TTGEN_ORG_NAME="PSG College of Technology"
uv run tt serve --port 8000 --proxy
```

As a systemd service (`/etc/systemd/system/timetable.service`):

```ini
[Unit]
Description=Timetable
After=network.target

[Service]
User=timetable
WorkingDirectory=/opt/timetable
Environment=TTGEN_HOME=/var/lib/timetable
Environment=TTGEN_SECURE_COOKIES=1
ExecStart=/opt/timetable/.venv/bin/tt serve --host 127.0.0.1 --port 8000 --proxy
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

## HTTPS

Caddy gets and renews a certificate by itself:

```
timetable.example.edu {
    reverse_proxy 127.0.0.1:8000
}
```

With nginx, pass the usual headers. No long timeout is needed: generating
runs in the background and the page polls for the answer.

```nginx
location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

Once HTTPS works, set `TTGEN_SECURE_COOKIES=1` so the sign-in cookie is never
sent over plain HTTP. Run with `--proxy` behind a proxy so the sign-in brake
counts failed attempts per real client address, not per proxy. The proxy's
address must be in `TTGEN_TRUSTED_PROXIES` (default `127.0.0.1`, which is
right when the proxy runs on the same machine).

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `TTGEN_HOME` | `data/` in the checkout | the database (`state/ttgen.db`) and its backups |
| `TTGEN_ORG_NAME` | PSG College of Technology | shown on every page |
| `TTGEN_SESSION_HOURS` | 12 | how long a sign-in lasts |
| `TTGEN_SECURE_COOKIES` | off | `1` once served over HTTPS |
| `TTGEN_ADMIN_USERNAME`, `TTGEN_ADMIN_PASSWORD` | unset | create this admin at start-up if there are no accounts yet |
| `TTGEN_DATA_DIR` | `data/` | where the bundled example setups are read from |
| `TTGEN_MAX_SOLVES` | 2 | timetables generated at once; the rest wait in line. Each can use up to ~2 GB for a large department |
| `TTGEN_SOLVE_QUEUE` | 10 | how many may wait in line before a request is asked to try later |
| `TTGEN_SOLVER_WORKERS` | cores ÷ `TTGEN_MAX_SOLVES` | search threads per generation |
| `TTGEN_MAX_BODY_MB` | 5 | largest upload |
| `TTGEN_TRUSTED_PROXIES` | 127.0.0.1 | addresses whose `X-Forwarded-For` is believed (comma-separated, CIDR allowed) |
| `TTGEN_REQUIRE_COLLEGE_LIST` | off | `1`: refuse to publish a timetable that uses a teacher or room not on the college list. Turn on once the list is complete |
| `TTGEN_LOG_LEVEL` | INFO | how much the server logs |

## The first administrator

Either:

- open the site: with no accounts yet it shows **Set up your site**; or
- set `TTGEN_ADMIN_USERNAME` / `TTGEN_ADMIN_PASSWORD` before the first start;
  or
- `tt user add office --role admin --name "Timetable Office"` on the server.

Do the first-run step before the site is reachable from outside, so nobody
else can claim the administrator account.

**Locked out?** On the server, `tt user passwd <username>` sets a new password
(and re-enables a disabled account). `tt user list` shows everyone.

## Backups

Everything worth keeping is one file, `state/ttgen.db` under `TTGEN_HOME`:
accounts, published timetables, saved setups, drafts, the college lists and
the activity log. `tt backup` copies it safely while the site runs and keeps
the newest 14 copies:

```bash
tt backup                                  # into state/backups/
tt backup --to /mnt/backups --keep 30      # somewhere else
docker compose exec timetable tt backup    # with Docker
```

Run it every night, for example from cron:

```
15 2 * * *  cd /opt/timetable && TTGEN_HOME=/var/lib/timetable .venv/bin/tt backup --to /mnt/backups
```

A backup on the same disk is lost with the disk, so copy the folder to
another machine as well.

**Try a restore once before going live.** Stop the service, copy a backup
over `state/ttgen.db`, delete `ttgen.db-wal` and `ttgen.db-shm` beside it if
they exist, and start the service.

## Things to know

- **Run a single process.** Going live and the generation queue are
  coordinated inside one process. A second `tt serve` on the same database
  refuses to start. One process serves a whole college's reads comfortably.
- A restart stops a generation in progress; generate again. A timetable
  already generated is kept for 14 days and can still be published.
- The database upgrades itself on start-up after an update. Take a backup
  before upgrading.
- Passwords are stored as scrypt hashes and sessions as SHA-256 digests; the
  database never holds anything that can be used to sign in directly.
- Failed sign-ins are slowed: 5 per username or 30 per address in 15 minutes,
  after which the site asks the person to wait.
- `GET /healthz` returns `{"ok": true}` when the app and its database are up.
  Point your monitoring at it.
