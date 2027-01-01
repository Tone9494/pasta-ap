# PASTA

**Progression And Sphere Tracking for Archipelago** tracks multiworld checks,
progression spheres and slot claims. Users sign in with Discord to create rooms
from tracker links and `.archipelago` uploads, follow rooms and manage claims.
Room admins control visibility, presentation and check releases.

PASTA consists of a Flask frontend and background workers sharing PostgreSQL.
The frontend submits work through room statuses and request flags. The backend
generates room data, refreshes trackers, sends releases, synchronizes Cheesy
claims and archives rooms.

## Requirements

- Python 3.11 or newer and a virtual environment.
- A PostgreSQL server and an administrator account for initial schema setup.
- A Discord application with an OAuth2 client ID, client secret and redirect URI.
- HTTPS access to supported tracker hosts and WebSocket access to room server
  ports when using releases. Additional allowed hosts are configured in the
  database; see the [database reference](database/README.md).

Run the following commands from the project root.

## Installation

Create and activate a virtual environment:

```sh
python -m venv .venv
```

On Linux or macOS, activate it with `source .venv/bin/activate`. In Windows
PowerShell, use `.\.venv\Scripts\Activate.ps1`.

Install the application dependencies:

```sh
python -m pip install -r requirements.txt
```

[requirements.txt](requirements.txt) pins the direct application dependencies
to specific versions of Flask, requests, SQLAlchemy, `psycopg[binary]`,
websockets and Gunicorn. There is no separate asset build step.

## Configuration

Copy `env.example.txt` to project-root `env.txt` and replace its placeholders:

- `DATABASE_URL`: the application PostgreSQL connection, for example
  `postgresql+psycopg://tracker_user:YOUR_PASSWORD@127.0.0.1:5432/tracker_db`.
- `DISCORD_CLIENT_ID` and `DISCORD_CLIENT_SECRET`: your Discord OAuth2 credentials.
- `DISCORD_REDIRECT_URI`: register this exact URI in the Discord application.
  For local use, the example is `http://127.0.0.1:5000/auth/callback`.
- `FLASK_SECRET_KEY`: a persistent random secret for signing sessions. Generate
  one with `python -c "import secrets; print(secrets.token_hex(32))"`.

Both components load `env.txt`, then project-root `.env`, then explicit
environment variables; later sources take precedence. Keep local configuration
out of version control. The frontend also accepts `FLASK_DEBUG`, defaulting to
`false`.

`DEV=TRUE` disables scheduled tracker refreshes, tracker schedule initialization
and timed Cheesy synchronization. Manual requests and Cheesy synchronization
on opening the admin pages remain active. The worker can still process queued
releases and open WSS connections. Mock the WebSocket transport for isolated
release tests.
The generator limits decompressed multidata to 256 MiB before unpickling.
This fixed limit is separate from the 100 MiB
selected-upload and 400 MiB HTTP request limits. Decoded Python objects may
require more memory than the decompressed input.
Performance settings and their defaults are described in
[Performance observability](PERFORMANCE_OBSERVABILITY.md).

## Database setup

For a new local installation, create the application role and database using a
PostgreSQL administrator account. These commands prompt for the role password:

```sh
createuser --username=postgres --pwprompt tracker_user
createdb --username=postgres --owner=tracker_user tracker_db
```

If you use different names, adjust `DATABASE_URL` and the role name in
`database/scripts/04_grant_app_user_privileges.sql`.

Run the setup scripts in order against that database:

```sh
psql --username=postgres --dbname=tracker_db --set=ON_ERROR_STOP=1 --file=database/scripts/01_create_db_tables.sql
psql --username=postgres --dbname=tracker_db --set=ON_ERROR_STOP=1 --file=database/scripts/02_create_db_constraints.sql
psql --username=postgres --dbname=tracker_db --set=ON_ERROR_STOP=1 --file=database/scripts/03_create_db_indexes.sql
psql --username=postgres --dbname=tracker_db --set=ON_ERROR_STOP=1 --file=database/scripts/04_grant_app_user_privileges.sql
```

Use connection options matching your server if it is not local. Run the setup
before starting the application. Frontend ORM initialization alone does not
install the complete schema. Checks share `room_items` and the resolved
`room_items_view`. Each confirmed copy of an item covers its earliest uncovered
progression occurrence for the receiving slot. The backend stores the inclusive
sphere limit and one blocking item ID in `room_players`. Open lists can display
In Logic flags directly from the finder. Logic filters and resolved rows use
`room_items_logic`.
All operations are scoped by `room_id`. See the
[database reference](database/README.md).

## Running locally

Activate the virtual environment in two terminals. Start the frontend in one:

```sh
python frontend/app.py
```

Open `http://127.0.0.1:5000`, sign in with Discord and use Help for the room
workflow. Start the backend in the other terminal:

```sh
python backend/main.py
```

The backend starts its generator and Cheesy helpers itself. Run exactly one
main refresh worker per database. The frontend and generator must share
`room_extracted_data/`. The generator polls PostgreSQL for new rooms, reads
`room_<id>.archipelago` directly into memory and archives the original in
`done/` or `failed/` after the room status commits. Keep these directories
on the same filesystem for atomic moves.

## Deployment

The direct frontend command uses Flask's development server. For a Unix
deployment, Gunicorn can serve the application behind an HTTPS reverse proxy:

```sh
gunicorn --chdir frontend --workers 4 --bind 127.0.0.1:8000 app:app
```

Configure the Discord redirect URI for the public HTTPS address and use the
same session secret for all frontend workers. Run the backend separately under
your process supervisor. The [backend reference](backend/BACKEND_OVERVIEW.md)
describes helper shutdown and restart behavior. Deployment is manual.

## Project references

- [Synchronization intervals](shared/sync_intervals.py) for tracker refreshes,
  Cheesy, worker polling, retries and restarts.
- [Backend](backend/BACKEND_OVERVIEW.md): generation, refresh scheduling,
  releases, synchronization and cleanup.
- [Frontend overview](frontend/FRONTEND_OVERVIEW.md): pages, room flows and rendering.
- [Frontend Core](frontend/features/core/CORE.md): modules, routes, access rules,
  filters and live updates.
- [Database](database/README.md): schema setup, models and shared data contracts.
- [Performance observability](PERFORMANCE_OBSERVABILITY.md): measurements,
  configuration and interpretation.

## Versioning

Root `version.txt` contains independent `backend = MAJOR.MINOR.PATCH`,
`frontend = MAJOR.MINOR.PATCH` and `database = MAJOR.MINOR.PATCH` values.

- MAJOR: incompatible changes.
- MINOR: compatible new features.
- PATCH: fixes, small corrections and internal improvements.
