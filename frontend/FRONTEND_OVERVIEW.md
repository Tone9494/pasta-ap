# Frontend Overview

## Purpose and structure

The PASTA Flask frontend provides Discord login, room creation and navigation,
check views, claims, room administration and release requests. PostgreSQL holds
shared room state; each browser keeps its applied filters and identity in a
Flask session. The backend consumes the work flags written by frontend actions.
Checks use the shared `room_items` table and `room_items_view`, always scoped by
`room_id`. Startup verifies shared check storage before ORM initialization.

`app.py` owns application setup and every HTTP route definition. Routes coordinate
request validation, access checks, domain operations and responses. Short helpers
for dashboard and release routes remain alongside the routes.
`features/core/` owns domain operations, data reads, request hooks, filter
persistence, room-table preparation and room-page/live-fragment rendering.
Project-root `database/` provides SQLAlchemy sessions/models,
room object naming and schema setup. `templates/` contains pages and room
fragments; `static/` contains browser controls and live updates. The Open,
Marked and Collected room templates share `static/room.css`; template-local
styles set their layout differences.

See the [core reference](features/core/CORE.md) for the full route, permission,
transaction and helper contracts, the [database reference](../database/README.md)
for setup, and the [project overview](../README.md) for component links.

## Core responsibilities

| Modules | Responsibility |
| --- | --- |
| `auth.py`, `pages.py`, `config.py` | Discord login, session/CSRF helpers, dashboards and frontend configuration. |
| `request_hooks.py` | Ordered request-hook registration, maintenance redirects and request measurement lifecycle. |
| `checks.py`, `rooms.py` | Tracker validation, room creation/lookup, failed-room retry and lifecycle requests. |
| `room_uploads.py` | Bounded `.archipelago`/ZIP reading, atomic upload publication and shared validation messages. |
| `room_filters.py` | Progression vocabulary, category aliases and explicit normalization policies. |
| `room_filter_state.py` | Filter form handling, slot bitsets, selection resolution and per-room session persistence. |
| `room_view_context.py` | Open/Marked/Collected table contexts, filter options, summary links and workload measurements. |
| `room_views.py` | Shared room navigation, page rendering, refresh metadata and consistent live-fragment responses. |
| `room_queries.py`, `room_metadata.py`, `room_spheres.py` | Detail rows, shared metadata, sphere boundaries and summaries. |
| `room_claims.py`, `room_fillers.py` | Slot ownership and permitted check marking/returning. |
| `room_settings.py`, `room_followers.py` | Room settings, visibility, follows and admin membership. |
| `room_roundup.py` | Roundup statistics, pure range calculation and copyable text formatting. |
| `room_sync.py`, `room_releases.py` | Refresh/Cheesy requests, release settings, connection verification and release queues. |
| `room_live_updates.py`, `performance.py` | Revision-based live reads and request-local technical measurements. |

## Dashboard, uploads and access

During maintenance, the configured Discord superuser can sign in and use
the site with their regular permissions. A banner indicates that maintenance
is active. Other visitors see the maintenance page. See
[Maintenance access](features/core/CORE.md#maintenance-access) for details.

The Help page at `/help` provides an English guide with User and Creator/Admin
sections covering room access, slot claims, filters, check markings, room
creation, administration, roundup and releases. The introduction links to the
Discord discussion thread. User is selected initially; the buttons switch
between the two sections, showing only the selected guide without scrolling.

The dashboard opens existing rooms and accepts creation uploads. Tracker input is
normalized and checked against the allowlisted HTTPS hosts. Public rooms can be
resolved from tracker input. Link-only rooms require a direct room link; private
rooms require room-admin access.

New-room creation requires login and room-creation permission. Room admins
can retry their failed rooms even when they cannot create new rooms. Both
retry paths verify room-admin membership before reading uploads or changing
files or status. The dedicated retry flow can replace the tracker link.
Both paths use the same upload reader after their eligibility checks. Request
size is limited to 400 MiB and the selected `.archipelago` data to 100 MiB.
ZIP processing reads the first eligible archive entry, enforces entry, size and
compression limits and rejects encrypted entries. New rooms are resolved by
their created seed. Publication locks the matching room row, writes the upload
through a same-directory temporary file and publishes the complete
`room_<id>.archipelago` atomically. Retries recheck `failed` after acquiring the lock,
so concurrent submissions cannot replace an already accepted retry. Failed
initial publication marks only a still-`new` room as failed.

Private rooms restrict following and check marking to room admins, including
when a non-admin has an existing slot claim. Failed room-option queries return
HTTP 503 and abort the action; missing option rows use the documented defaults.
Known-seed Cheesy synchronization remains available to logged-in users under
its own access rules.

## Room views and filters

Rooms expose User Open, User Marked, User Collected, Admin Open, Admin Marked and
Admin Collected views. Room admin membership grants access to Admin View and
room management on all devices. On small screens, Menu opens site navigation
and Filters opens the room controls. The room list uses cards when its columns
would be too narrow to read comfortably.

Open rows contain Open checks, Marked rows Filler/Bugged checks, and Collected
rows Release/Checked checks. Marked and Collected cover all spheres. User Open
shows checks through the effective current sphere. Room admins can enable
In Logic indicators and filtering within that range or also show later In Logic
checks. Admin Open always offers logic indicators and both logic filters.
Above the Open list, Open Checks Shown counts the displayed rows after filtering
and the row limit. In Sphere Logic counts the displayed rows with a green ring
when logic indicators are enabled.
Admin optional columns follow room settings; Admin Marked shows
all optional columns and prioritizes progression checks. Public Marked does not
prioritize progression. Collected rows support Finder, Receiver or Both matching.

SQL applies filters and deterministic ordering before the 5,000-row detail limit.
Text sorting ignores case and preserves displayed spelling. Progression categories
are Normal, Progression, Useful and Trap, with numeric aliases `0`, `1`, `2`, `4`.
UI normalization ignores unknown categories; direct readers reject unsupported
textual categories. Live JSON inputs have their own type and size validation.

Applied Open/Collected filters share per-room session state across user/admin
views. The bitset uses a verified room-wide slot order. Each view lists
the available names and keeps the applied selection even if none match.
Marked selections apply to the current page only. Opening Marked selects
all available slots. An explicit maximum sphere remains fixed, while an
unset maximum grows with available spheres.

The Slots popout lets signed-in users switch between individual slots and
groups of slots claimed by each user. Unclaimed groups the available claimable
slots without an owner. Both tabs share a selection. Local search matches part
of a slot or user name regardless of case. Switching tabs or closing the popout
clears the search. All and Mine include slots hidden by the search. Apply saves
the selected slot names for Open and Collected, so a change in ownership alone
does not change the selection.

Collected views share data preparation and retain distinct admin/public summary
and navigation policy. Summaries reuse loaded sphere metadata. User summary mode
is Standard, Group Spheres or Hidden. Admin summaries use the standard layout.
In Admin Open and Marked, Progression restricts all summary counts to progression
items. In Logic restricts only Unfound to open In Logic locations. Total equals
Found plus Unfound. The two options work independently of the list filters.

## Claims, administration and releases

Logged-in users can claim free claimable slots and remove their own claims.
Successful claims create a missing follow. Users can mark or return checks for
their owned finder slots; admin actions use room-admin checks. Marking accepts
Filler or Bugged and preserves protected statuses. Successful changes publish
view revisions in the same database transaction.

Manage Room provides settings, admins, claims, roundup and release pages. General
settings include the name, sphere minimum, user summary policy, visibility and
optional admin columns. Unsaved settings trigger navigation warnings. The room
creator can request deletion through the backend lifecycle.
Manage Admins lists the creator, other admins and remaining followers in
that order, sorting each group by display name. Claim Slots asks for
confirmation before submitting a manual claim.

Roundup defaults to Disabled for Sphere Logic and includes every check in the
selected range. The two In Sphere Logic modes filter open checks in the selected
range or across all spheres. Found checks in scope count in both modes. The
filtered open checks determine the slot list, slot counts and ping recipients.
Roundup provides No Pings, Group Pings,
per-slot and grouped-per-user text. Grouped-per-user is the default. Sort by
offers Discord Name (default) and Open Checks (highest first). Both grouped
formats sort players by their total across slots when Open Checks is selected.
In both per-slot formats, Open Checks ranks unclaimed slots alongside claimed
entries. Discord Name lists unclaimed slots last.
All formats can show counts after slot names. Grouped slot lines show one
total after the last slot name and before the mention. Unclaimed slots show
individual counts. Percentages are truncated to two decimals. Pure helpers calculate
selection bounds and format text; the route owns authorization and loading.

Release settings contain the room port/password and creator-only policy. The
policy is enforced on the server. A confirmation dialog shows the item count
and the active sphere or separate Filler and Bugged counts. It highlights
progression items in the marked selection. The server checks the confirmed
sphere number before probing the AP connection and again when queuing the
release. The queue uses current eligible checks, so new Filler and Bugged
markings can be included in a marked release. Row requests and the room-level
pending signal commit together. Empty selections leave the signal unchanged.
The backend verifies the player count on each connection before sending
location checks.
Both refresh modes can confirm checks. Only a successful automatic refresh
reopens unconfirmed releases for reported slots.

The connection probe and backend sender share pure Connect payload/tag formatting
from `shared/archipelago_protocol.py`, using the `pasta_` client-tag prefix.
The probe sends Connect only, retains its own result/timeout policy and is
invoked through one synchronous event-loop entry point. The backend retains the
separate LocationChecks delivery flow.

## Live updates and measurements

`room_live_updates.js` polls revision/context state and requests rendered
fragments for the active view. Updates preserve unsaved controls, dialogs and
scroll anchoring. Tab-local applied filters travel with snapshot requests;
snapshots do not persist filters or request tracker work.

`layout.css` styles navigation and administration across screen sizes.
`room.css` and `room_layout.js` keep the filters visible and place the available
summary beside the list when the room and table widths allow it. Narrower
views start with both panels closed. The Filters and Summary buttons open
one panel at a time and preserve pending filter changes.
`room_filter_controls.js` manages finder selection, local slot search, quick
apply and dirty-state feedback.
`cheesy_claim_sync.js` manages the shared sync button and last-success display
on Claim Slots, Manage Admins, Manage Claims and Roundup. Opening an admin
section can request a background sync for a linked room. The control refreshes
only the affected list or roundup output. Each
initializer binds its rendered component once. Templates retain their specific
markup and dialogs, and the live controller owns fragment/request handling.

The refresh and Cheesy controls use POST requests with CSRF protection.
A room GET with `?refresh=1` can also queue a manual tracker refresh. Pending states
are polled while work is pending, with a two-minute limit for Cheesy. Claim-page and manage-page Cheesy routes keep their
own access rules. Shared browser time/refresh initialization runs from the base
template. The core reference defines endpoint-specific permissions.

Technical measurements use request-local context and an asynchronous writer
independent of domain transactions. They store named endpoints, durations,
controlled phases and numeric workloads without URLs, seeds, Discord identities,
sessions or payloads. See [performance observability](../PERFORMANCE_OBSERVABILITY.md)
for sampling and interpretation.

## Configuration and versioning

Configuration loads project-root `env.txt`, then `.env`, then environment
variables. `env.example.txt` describes the available settings without secrets.
The frontend uses `DATABASE_URL`, `FLASK_SECRET_KEY`, Discord OAuth settings and
the shared performance options. Dependencies are defined in root
`requirements.txt`; the frontend version is stored in root `version.txt`.
