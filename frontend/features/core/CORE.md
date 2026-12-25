# Frontend Core

The core package implements PASTA's frontend domain logic. The Flask
application in [`app.py`](../../app.py) owns application setup and every HTTP
route definition. Routes coordinate HTTP validation, access checks, domain
operations and responses. Focused core modules handle request hooks, filter
persistence, room-table preparation and shared page/live-fragment rendering.
They use the active Flask context without importing the application entry point.
The backend performs room generation, tracker polling, Cheesy claim
synchronization, release delivery and room cleanup against the same PostgreSQL
database.

## Contents

- [Module responsibilities](#module-responsibilities)
- [Configuration](#configuration)
- [Authentication and request context](#authentication-and-request-context)
- [Tracker validation](#tracker-validation)
- [Room lifecycle and access](#room-lifecycle-and-access)
- [Room settings and followers](#room-settings-and-followers)
- [Slot claims](#slot-claims)
- [Check states and actions](#check-states-and-actions)
- [Room views and filters](#room-views-and-filters)
- [Metadata, spheres and summaries](#metadata-spheres-and-summaries)
- [Roundup](#roundup)
- [Refresh and Cheesy synchronization](#refresh-and-cheesy-synchronization)
- [Releases](#releases)
- [Live updates](#live-updates)
- [Transactions and errors](#transactions-and-errors)
- [Performance measurements](#performance-measurements)

## Module responsibilities

| Module | Responsibility |
| --- | --- |
| [`auth.py`](auth.py) | Discord OAuth scope and the `login_required` decorator. |
| [`config.py`](config.py) | Frontend configuration, Discord endpoints and tracker host allowlist. |
| [`checks.py`](checks.py) | Tracker URL normalization, validation, external room verification and UID extraction. |
| [`pages.py`](pages.py) | Session user, CSRF tokens, safe redirects, dashboard rendering and maintenance options. |
| [`request_hooks.py`](request_hooks.py) | Hook registration, device detection, maintenance redirects, smartphone restrictions and request measurement lifecycle. |
| [`rooms.py`](rooms.py) | User persistence, room creation, lookup, context, failed-room retries and deletion requests. |
| [`room_settings.py`](room_settings.py) | Shared room options and atomic room-name/option saves. |
| [`room_followers.py`](room_followers.py) | Dashboard memberships, follow toggles, follower lists and admin roles. |
| [`room_claims.py`](room_claims.py) | Slot and claim lists, claim ownership, claiming and claim removal. |
| [`room_fillers.py`](room_fillers.py) | User/admin marking, returning marked checks and admin review. |
| [`room_filters.py`](room_filters.py) | Shared progression/slot vocabulary and boundary-specific normalization. |
| [`room_filter_state.py`](room_filter_state.py) | Filter form handling, slot-bitset encoding, applied selection resolution and session persistence. |
| [`room_view_context.py`](room_view_context.py) | Shared table preparation, filter options, sphere summaries, summary links and workload measurements. |
| [`room_views.py`](room_views.py) | Room navigation, refresh metadata, shared page rendering and consistent live-fragment responses. |
| [`room_queries.py`](room_queries.py) | Explicit detail readers with common SQL filters, ordering, execution and row formatting. |
| [`room_metadata.py`](room_metadata.py) | Shared per-sphere aggregates and filter options. |
| [`room_spheres.py`](room_spheres.py) | Current/release spheres, user limits, summaries and open checks per slot. |
| [`room_roundup.py`](room_roundup.py) | Range statistics, selection bounds and pure roundup text formatting. |
| [`room_uploads.py`](room_uploads.py) | Bounded upload reading, ZIP entry selection, atomic publication and validation messages. |
| [`room_sync.py`](room_sync.py) | Refresh/Cheesy requests, pending states and missing-options repair. |
| [`room_releases.py`](room_releases.py) | Release settings, connection verification and atomic release requests. |
| [`room_live_updates.py`](room_live_updates.py) | View revisions, context fingerprints, live-filter validation and strict reads. |
| [`performance.py`](performance.py) | Request-local measurements and background-job request telemetry. |

Core modules use [`session_scope()`](../../../database/db.py) for database work.
Shared object names come from [`room_tables.py`](../../../database/room_tables.py).
The read modules use the base table `room_items` for aggregates and detail
selection, resolving player and datapackage fields through joins. Every read
and write binds `room_id`; check IDs alone do not identify a row across rooms.
Failed-room cleanup deletes its check rows without dropping shared storage.

## Configuration

[`shared/config.py`](../../../shared/config.py) loads root `env.txt`, root `.env`
when present, and environment variables. `.env` overrides entries from `env.txt`;
environment variables override file values. Available keys are illustrated in
[`env.example.txt`](../../../env.example.txt).

`config.py` exposes Discord OAuth endpoints, client credentials, redirect URI,
`FLASK_SECRET_KEY`, `FLASK_DEBUG`, `DEV` and performance settings. An empty Flask
secret key prevents startup. The database layer obtains `DATABASE_URL` from the
same shared loader and requires a PostgreSQL URL.

## Authentication and request context

Discord login requests the `identify` scope. The callback in `app.py` validates
the OAuth state, exchanges the authorization code, fetches the Discord user and
persists the ID, username and global name through `rooms.upsert_discord_user`.
New users receive `can_create_room=True`. The session stores the user's ID,
username, global name and avatar. Return URLs must be relative application paths.

`auth.login_required` redirects anonymous requests to login with the requested
path as `next`. Room-specific permissions are checked separately by their
routes. `pages.get_user` reads the Flask session; `pages.get_viewer_id` returns
its normalized user ID or an empty string. Template context contains the
current user and a session CSRF token; token comparison uses `hmac.compare_digest`.
Form actions submit the token in their form data; live-update POSTs use
`X-CSRF-Token`.

`pages.render_dashboard` loads the signed-in user's followed rooms.
`pages.get_active_maintenance_options` reads `website_options`; when maintenance
is enabled, the request hook in `request_hooks.py` redirects normal pages to
`/maintenance`, where the finish time and reason are displayed.

`request_hooks.register(app)` installs the performance start hook, maintenance
redirect and smartphone restriction in that order, followed by response and
teardown measurement hooks. `app.py` registers the template context processor
and upload-size error handler directly.

## Tracker validation

[`shared/trackers.py`](../../../shared/trackers.py) always allows the primary
tracker host. Other hosts require a matching `tracker_hosts` database row. For
these hosts, each link validation or release probe reads the current permission
once without caching. The frontend uses SQLAlchemy sessions; backend URL helpers use the
worker's existing psycopg connection. Frontend normalization and strict format
validation remain in `checks.py`.

`checks.normalize_validate_and_check_tracker_url` validates dashboard Open,
Create and failed-room retry inputs before database or upload changes. Validation
checks the host, the URL format and then the external room, in that order.

Normalization trims whitespace, supplies `https://` when no scheme is present
and reduces tracker paths to `/tracker/<id>`, discarding subsequent path
components, query parameters and fragments. Validation requires HTTPS, an
allowlisted authority and an ID containing only letters, digits, `_` or `-`.
Unknown hosts and malformed links receive distinct English error messages.
Database lookup failures receive a temporary host-check error and prevent
tracker HTTP requests, release probes and release queue submissions.

The room check makes one `GET /api/static_tracker/<id>` with redirects disabled,
a 3.05-second connect timeout and a 10-second read timeout. HTTP 404 and a
successful response containing `This page is out of logic!` identify a missing
room. Other unsuccessful responses and network failures identify an unreachable
tracker. JSON must contain nonempty `player_game` and `player_locations_total`
lists, positive player IDs, nonblank game names and nonnegative location totals
for every player. A valid room may have zero locations or no collected checks.

`checks.extract_tracker_uid` extracts the case-sensitive UID from a stored
tracker link for options, synchronization and releases. It does not perform
host validation and preserves inner path components; callers accepting user
input must use the full validation flow.

## Room lifecycle and access

`rooms.create_tracker_link_entry` creates a unique random seed, the tracked room,
the creator's admin membership and initial room options in one transaction.
`rooms.can_user_create_room` reads the user's creation permission. The backend
generates the room's data and manages its lifecycle.

| Room state | Meaning |
| --- | --- |
| `new` | Queued for generation. |
| `generating` | The backend is building the room's data. |
| `ready` | Available for room actions. |
| `stale` | Available, with an inactivity label and reduced automatic polling. |
| `failed` | Generation failed; an authorized retry can return it to `new`. |
| `delete` | Queued for backend cleanup and archival. |
| `done` | Completed; the backend archives it and removes active room data. |

Ready and stale rooms offer the same claims, refresh and release actions. Page
views do not request a tracker refresh or reactivate stale rooms.

`rooms.get_room_view_context` loads metadata, options, creator display name and
the viewer's follower/admin membership. A blank name is displayed as `Temp Room`.
An unknown active seed is checked against `tracked_rooms_done` so the dashboard
can distinguish completed, deleted and nonexistent rooms.

Room visibility is stored by `room_options.is_private` and `is_link_only`:

| Visibility | Tracker-link input | Direct room link and existing follows |
| --- | --- | --- |
| Public | May resolve to the room. | Available under normal room rules. |
| Link only | Rejected before a seed is disclosed or an upload is changed. | Available under normal room rules. |
| Private | Restricted to room admins. | Restricted to room admins. |

The two visibility flags cannot both be enabled. Tracker-link lookups use strict
option reads; a read failure does not disclose a room seed. Admins can retry
their own assigned failed link-only room through the authorized retry flow.

Failed-room retries either retain the tracker link or replace it after
validation; both require the actor's existing admin membership for the failed
room before reading uploads or changing files/status. Both lock the tracked-room
row, recheck its failed state and invoke the upload callback before resetting
generation errors and queuing generation in that transaction. Failed-room
deletion removes its generated table/view and tracked record. A creator's delete
action on a managed room sets
`delete`; the backend archives and cleans up the room transactionally.

### Room uploads

`room_uploads.read_room_upload_bytes` reads `.archipelago` uploads and the first
eligible `.archipelago` entry in ZIP archive order. Names are matched without
case sensitivity. Reads use 64 KiB chunks, with a 100 MiB selected-file limit,
2,000-entry ZIP limit and maximum compression ratio of 200. Encrypted entries,
empty files, invalid ZIP data and exceeded limits receive English validation
messages. Flask and the route size guards enforce a 400 MiB request limit.

The Create route checks tracker visibility/status, login and room-creation
permission before reading an upload. Reusing a failed room through Create also
requires the actor's admin membership for that room. The dedicated retry route
checks the actor's admin membership and the room's failed state, then validates
the replacement tracker. Both routes use the same byte reader and
`room_uploads.store_room_upload`. New rooms are resolved by their created seed
through `rooms.get_room_id_by_seed`; `rooms.publish_new_room_upload` locks and
rechecks the new row before publishing. An initial publication error conditionally
marks only a still-new room as failed.

`store_room_upload` writes `room_<id>.archipelago` through
`shared.atomic_files.atomic_write`: an exclusive temporary file in the same
directory is flushed, synced and atomically replaced. The helper cleans up its
temporary file on ordinary failures. It then removes stale prepared JSON while
the caller still holds the tracked-room lock. Retry status and optional tracker
changes commit after publication; a waiting retry rechecks the status before
touching files. Filesystem replacement and database commit are separate operations:
a failed retry commit can leave a complete upload with a failed room, which the
generator cannot claim.

The backend limits decompressed multidata to a fixed 256 MiB before unpickling.
The global 413 handler owns
request-parser size failures, while upload validation errors render the route's
dashboard state.

## Room settings and followers

`room_settings.get_room_options_for_room_id` uses the caller's session and only
reads. Missing options default to sphere 1, public visibility, hidden optional
admin columns and summary mode `standard`. A stored null minimum sphere remains
`None`. Failed option queries raise `RoomOptionsReadError` in all read modes;
the caller's transaction rolls back. The frontend returns HTTP 503 without room
data or database error details, and performs no following or marking action.

`room_settings.rename_room_name` saves the name and supplied options together.
Omitted options preserve their current values. The HTTP route limits names to
64 characters and bounds the configured minimum sphere by the current and final
spheres. Summary modes are `standard`, `group_spheres` and `hidden`; invalid
modes and conflicting visibility flags are rejected before writes. Saving
options preserves request flags, scheduling, update time and release settings.
Changed names/options publish a view revision in the same transaction; unchanged
saves do not. Options are read strictly during saves so a read error rolls back
the operation. If the stored tracker link has no extractable UID, only the name
can be saved.

`room_followers.get_followed_rooms_for_user` orders the dashboard by room creation
time descending and excludes private rooms for non-admins. It reads options in
the same session. Open links point to the user view; ready/stale admins also
receive a Manage link. Link-only follows retain their direct links.

Follow toggles add or delete the target membership. Private rooms reject
non-admin follow and user marking requests with HTTP 404, including users with
existing slot claims. The route prevents room admins from toggling their
membership away. Admin management lists the creator first, then followers by
display name and Discord ID. Role changes require an admin actor and an existing
target follower. The creator cannot be demoted.
Actual role changes publish a revision atomically.

## Slot claims

`room_claims` stores ownership in `room_players.claimed_by_discord_id`.
`room_has_name(db_session, room_id)` checks that the room exists and has a
nonblank name. Claim actions require that condition and enforce actor and slot
permissions separately. Only claimable slots participate; ItemLink groups can
appear in room data without being claimable.

`claim_slot_for_user` accepts a slot name or alias, prefers an exact name match
and resolves it to the canonical name. It rejects another user's existing
claim. Claiming updates claimable players with that canonical name and creates
a missing non-admin follow in the same transaction, preserving existing admin
membership. Repeating an owned claim succeeds without publishing a new revision.

Claim lists cover the viewer's own claims, claims in their admin rooms and
room-specific slot entries. Slot names can belong to multiple player records;
claim lists group by the relevant room, name and owner. A user can delete their
own claim or all their claims in a room. Admin claim deletion additionally
checks the actor's room membership inside the database transaction. Successful
ownership changes publish a revision.

## Check states and actions

`check_status` defines membership in check views:

| View | Status values |
| --- | --- |
| Open | `Open` |
| Marked | `Filler`, `Bugged` |
| Collected | `Release`, `Checked` |

`Checked` means tracker-confirmed. `Release` means successfully sent to the
Archipelago server and awaiting tracker confirmation. Only the backend's first
transition to `Checked` sets `checked_at`, using the database clock. Subsequent
refreshes, marking and releases preserve that timestamp. Unknown status values
and null are excluded from the three views and prevent completion until the
tracker confirms them.

`room_fillers` accepts `mark_status=Filler` or `Bugged`, defaulting to `Filler`.
Users may mark checks for their claimed finder slots; admins have a separate
marking route. The shared write helper locks the target row, applies a status
change only when necessary and publishes the revision atomically. Marking and
Confirm preserve an existing `Bugged` status. Return and Reject move marked
checks to `Open`; marking/review never downgrade `Release`, `Checked` or unknown
states. A user's return action checks the finder player ID, room, claimability
and current ownership within the update itself.

The Open dialog offers No, Bugged and Yes, with Yes focused initially. Marked
Bugged rows are violet in user and admin views, including after live updates.
In the admin view this color takes precedence over progression highlighting.


## Room views and filters

The six routes are `/room/<seed>/all`, `/marked`, `/collected`, `/admin/all`,
`/admin/marked` and `/admin/collected`, with the latter suffixes relative to the
same room. The default room route and unknown GET subpaths redirect to the
appropriate view. Admin routes require admin membership; smartphone room
requests use the user context. Manage pages are unavailable on smartphones.

| View | Sphere range | Columns and selection |
| --- | --- | --- |
| User Open | Through the effective current sphere. | Sphere, finder, location and finder game; slots match the finder. |
| User Marked | Through the effective current sphere. | The same four columns, with no progression priority. All slots are selected on entry. |
| Admin Open | All available spheres. | Optional progression, receiver and item columns follow room settings. Slot matching includes the receiver when visible. |
| Admin Marked | All available spheres. | All optional admin columns are shown; progression checks take priority. All slots are selected on entry. |
| User/Admin Collected | All available spheres. | Separate collected template; slot matching can be Finder, Receiver or Both. |

`get_unchecked_masterdata_rows` requires the keyword-only `view_mode`:
`open` selects Open checks and `marked` selects Filler/Bugged checks. Unsupported
modes raise `ValueError` before a database query. Selected slots match the finder
and, where enabled, the receiver. Collected rows use `get_checked_masterdata_rows`.

`room_queries` applies filters and ordering in SQL before the 5,000-row detail
limit. One statement materializes the selected rows, then resolves remaining
display fields and restores the requested ordering. Player-name filters resolve
matching IDs within the room before selecting checks. Fields required by sorting
are resolved before the limit. Correlated primary-key lookups
resolve location and item entries. Text ordering for finder, receiver, item,
location and game uses `LOWER(...)` in either direction. Numeric sphere/progression ordering retains
numeric semantics. Secondary ordering is sphere, finder and location ascending,
omitting the selected primary column, followed by ID ascending. Secondary text
ordering is also case-insensitive. Admin Marked progression priority precedes
these terms. Displayed spelling is preserved.

Progression is a bitmask: 0 is Normal, bit 1 Progression, bit 2 Useful and bit 4
Trap. Selecting multiple categories matches any selected category. The filter
is available where progression is visible; it does not affect the User Marked
priority or expose progression there. The query readers also accept numeric
category values `0`, `1`, `2` and `4`. Collected slot matching accepts `sender`
as Finder.

`room_filters` owns the common vocabulary and aliases. UI progression selections
ignore unknown values and use canonical category order. Query readers reject
unsupported textual categories before SQL, including when progression filtering
is disabled; blank and unmapped numeric strings are ignored. Collected slot
matching defaults to Both for unsupported values.

`room_filters.parse_sphere_filter` handles sphere values for forms, query
readers and live JSON. Blank values leave a bound unset. Nonblank values use
ASCII digits, allow surrounding whitespace and must fit the range 0 through
2,147,483,647; each input is at most 32 characters. Invalid submitted form or
live values return HTTP 400. Query readers return no detail rows for invalid
or reversed bounds without executing SQL. Reading saved filters discards invalid
sphere values while preserving the remaining selections. Public room views
continue to apply their automatic sphere cap.


Filters use Min/Max sphere inputs, a dual slider and multiple slot selection.
The slider is displayed only when the highest available sphere is greater than
1. Inputs normalize on blur, Enter or submission, allowing temporary empty or
out-of-range values while typing. The Mine and All quick buttons apply their
slot selection immediately.

The Slots popout has a search field above its options. Typing shows only slot
names containing the search text, ignoring case, without changing checkbox
selections or applying filters. The search text is not submitted or persisted;
closing the popout clears it and restores all options. All and Mine in the
popout operate on the full list. Newly added live options follow the current
search, and Enter in the search field does not submit the filter form.

`room_filter_state.py` handles filter forms, slot-bitset encoding, selection
resolution and persistence. Applied filters share a per-room Flask-session state
across Open/Collected and user/admin views. Slot selections use a hexadecimal
bitset against the sorted
finder list. Marked views do not persist their filter selection. Live updates
carry the tab's resolved applied filters separately and preserve unsaved form
inputs. An unset maximum grows with available spheres; an explicit maximum
continues to constrain the result.

`room_view_context.py` prepares table contexts for all six room views. Collected
views share `_prepare_collected_room_table` for claims, checked-mode metadata,
filter resolution, detail rows and common context. Their admin/public
builders apply their own summary policy and navigation. Each view reuses its
loaded sphere rows for the summary and emits workload measurements once.

## Metadata, spheres and summaries

`room_metadata.get_room_view_metadata` builds one SQL statement through
`_build_room_metadata_query`. It first groups the base room table by sphere,
check status and progression membership, then sums these groups into per-sphere
total, collected, found, open and marked counts and their progression variants.
Separate aggregates collect distinct matching finder/receiver IDs when filter
options are requested; receiver IDs are collected only when needed. Counts and
ID arrays share the statement's snapshot. These stages can scan the base table
more than once.

The helper resolves only those matching IDs to names in a separate session.
The resulting `sphere_rows` are reused by summary and auto-limit calculation
within the request.

Collected counts include `Release` and `Checked`; found counts additionally
include `Filler` and `Bugged`. Open counts and roundup pings include only `Open`.
These decisions use status values.

`room_spheres.get_room_sphere_state` returns the current, first and last spheres
in one aggregate. The current display sphere is the first sphere containing
`Open`, or the final sphere if no open checks remain. The effective user limit
raises this value to at least `minimal_sphere_shown` and caps it at the last
sphere. No metadata yields no user-detail range. User Open/Marked filters and
user sphere-detail access obey this same limit.

`get_release_sphere_for_room` uses the first sphere containing `Open`, `Filler`
or `Bugged`, returning `None` when no releasable checks remain. This boundary
is independent of the display limit.

Summaries use the shared sphere metadata independently of table filters:

| Mode | User summary behavior |
| --- | --- |
| `standard` | Per-sphere rows, with consecutive complete spheres combined. |
| `group_spheres` | At most two rows: through the current sphere and after it. Empty groups are omitted. |
| `hidden` | No summary rows or reserved summary space; aggregate totals remain available internally. |

Admin views use the standard summary. Admins viewing a user route follow its
user summary setting. Smartphones hide the right-hand summary. User detail
requests are denied for grouped/hidden summaries even if the client supplies
an admin flag. Eligible incomplete individual spheres in Open summaries show
open checks per finder slot; admin counts can be restricted to progression.

## Roundup

`room_roundup.get_roundup_data` aggregates a selected inclusive sphere range and
returns totals, found/open counts, open slot names, per-slot check counts,
claimed slot/user pairs, ping recipients and unclaimed slots. An inverted range
is normalized by swapping its boundaries.

Open checks are counted per finder before joining claim owners. When several
players share a slot name, each finder contributes once, avoiding inflated
counts from claim joins. Display names prefer a nonblank Discord global name,
then username, then Discord ID. Lists use deterministic name ordering.

`room_roundup.format_roundup_text` formats No Pings, Group Pings, per-slot and
grouped-per-user output without database or Flask access.
The default is grouped slot output. In per-slot and grouped slot lines, commas
separate slot names only. The optional Show amount of Checks in Slots
setting adds per-slot counts, or their sum for a grouped user line. Unclaimed
slots remain separate lines.

`resolve_roundup_sphere_range` derives the selection and input bounds from the
loaded sphere state. The route owns room/admin access, CSRF handling, data loading
and rendering. Percentages are truncated to two decimals, with zero for empty
totals. Formatting preserves the order supplied by the roundup data reader.

## Refresh and Cheesy synchronization

`room_sync.request_location_sync` sets `room_options.request_update` and
`request_cheesy_claim_sync` sets `request_cheesy`. Each updates the tracker UID
and its own request flag, preserving the other flag, options, update time and
scheduling fields. Missing options are inserted with defaults. The backend
processes both requests; the frontend only requests work and reads its status.

`get_room_update_state` distinguishes read failure, a missing options row and
an existing row using `read_ok` and `has_row`, and supplies `request_pending`,
`last_update` and the view revision. After a successful missing-row read, the
application may call `ensure_room_update_row`, whose conflict-safe insert leaves
existing rows unchanged, then read again. A failed read does not trigger repair.
Cheesy status reports the pending flag, last successful timestamp, whether
the latest attempt failed and whether a tracker is linked. An unavailable
status read returns HTTP 503. A missing options row has no pending request.

Cheesy request/status routes under `/room/<seed>/claim/` allow any signed-in
user with the seed, including for private rooms. POSTs require CSRF. The
corresponding `/manage_room/<seed>/claims/` routes require room-admin rights.
This permission is separate from access to the room's private views. The
backend Cheesy helper updates claims and follows atomically and keeps the flag
pending through processing. Claims synchronize for all visibility modes, but
automatic follows are created only for public rooms. Link-only rooms can be
followed manually through a direct room link; private rooms retain admin-only
access. Existing follows and admin roles are preserved. Multiple requests during
a run may coalesce.

The shared `cheesy_sync.html` control appears on Claim Slots, Manage Admins,
Manage Claims and Roundup. Its manual POST can create the first tracker.
The timestamp below the button updates locally every minute. Hovering shows
the exact local time. An unknown timestamp on a linked room is distinct from
a room that has never synced. A failure leaves the last success visible.

On General, Admins, Claims, Roundup and Release, the browser submits a
CSRF-protected POST to the admin status endpoint on page initialization.
A single conditional database update requests work only for linked, active
rooms outside the 15-minute success interval and 30-minute failure pause.
The admin opening check uses `CHEESY_ADMIN_INTERVAL` from
[`shared/sync_intervals.py`](../../../shared/sync_intervals.py) and remains
enabled in DEV. The Claim Slots page only
reads status on opening. General and Release have no manual sync control.

`cheesy_claim_sync.js` disables the button during synchronization and polls
pending work at 1.5-second intervals for up to two minutes. Manual retries
remain available after errors. On success it fetches the current page and
replaces only the slot or follower list. Roundup submits its current controls
and replaces just the output text. No full-page reload is needed.

## Releases

`room_releases` reads and saves the Archipelago port, optional room password and
creator-only permission. The creator-only setting is stored in
`room_options.only_admins_can_release`. All room admins can see the saved room
password. When creator-only mode is enabled, other admins cannot edit release
settings or trigger delivery. Routes enforce login, admin/creator permissions,
CSRF and a positive numeric port. The server does not impose a 65535 upper bound
in its port parser.

Release actions save settings, verify the connection and then request work.
The probe selects an eligible claimable slot, preferring one owned by the
requesting admin, and connects to `wss://<allowlisted-tracker-host>:<port>` using
the slot name, game, room password and a normalized requester tag. It sends
`Connect` only. On `Connected`, the probe compares the number of claimable
slots in this room with the player count in `slot_info`. Player slots (type 1)
count even when offline. Spectators and ItemLink groups are excluded. Only
`ok` permits queueing. A mismatch or unverifiable count returns
`room_size_mismatch`. Refusal or a timeout/closure
after opening returns `password_invalid`; opening/network failures return
`room_unreachable`. Socket opening allows 15 seconds, each of up to three
receives 6 seconds, ping 20 seconds and closing 10 seconds.

The synchronous validation entry point owns one `asyncio.run` invocation. The
probe and backend sender use the pure `shared.archipelago_protocol` Connect
builder and tag normalizer, using the `pasta_` client-tag prefix. Each supplies
its own UUID and identity/password
values; the probe converts an empty password to `None` before building the
payload. The probe's tolerant packet parser and bounded receive loop remain
specific to connection verification.

A marked release selects `Filler` and `Bugged`. A sphere release includes Open
checks through the release sphere and changes selected Open checks to Filler.
Requests publish the per-check work, the requesting admin's room-level pending
signal and the view revision together. Missing options or a failed signal write
roll back the check changes. Empty selections create no new signal.

The backend verifies the player count again on each connection before sending
`LocationChecks`. If verification fails, it stops the remaining groups.
Successful sends move checks to `Release`. Failed sends preserve `Bugged` and
return `Filler` checks to `Open`. Only checks selected for that attempt are
finalized. Requests added during delivery remain pending. Network communication holds no database
transaction or options-row lock. Each slot attempt has a fixed 30-second timeout
with separately bounded socket cleanup. Tracker confirmation then moves checks
to `Checked`. At least one successful slot delivery schedules an automatic
refresh four minutes later at stage 0 and preserves room status and any waiting
manual refresh. A manual refresh can reschedule the deadline and leaves
unconfirmed checks in `Release`. A successful automatic refresh reopens
unconfirmed checks for reported slots, even when the total is unchanged.
Reopening a check does not request another release.

## Live updates

`room_live_updates.bump_room_view_revision` increments the room's revision in
the caller's transaction. Missing options cause the write to fail. Actual
changes to claims, markings, visible settings and admin roles publish revisions;
repeated no-op actions do not. The backend publishes generation readiness,
new tracker counts, changed Cheesy claims and release results transactionally.

`context_key` hashes the viewer ID and visible room/membership options. It
detects context changes alongside the revision and is not an access credential.

| Endpoint | Request and result |
| --- | --- |
| `GET /room/<seed>/refresh-status?view=<view>` | Returns pending state, last-update ISO time, revision and context key. It reads no check table and renders no templates. |
| `POST /room/<seed>/refresh` | Requires `X-CSRF-Token`; queues manual refresh. Room navigation also supports the `refresh=1` entry point. |
| `POST /room/<seed>/live-data` | Accepts JSON `view` and `filters` plus `X-CSRF-Token`; returns head, rows, summary, heading and limit fragments, filter options and bounds. It neither persists filters nor requests tracker work. |

`room_views.render_room_view` coordinates shared page loading, access checks,
filter handling and template rendering. `room_views.build_room_live_data_response`
uses the same table builders to render fragments through Flask's `current_app`.
The HTTP routes and strict-read error handling remain in `app.py`.

View identifiers are `user_all`, `user_marked`, `user_collected`, `admin_all`,
`admin_marked` and `admin_collected`. Rights, smartphone rules, user sphere
limits and summary restrictions are validated server-side. Filter payloads are
limited to 1 MiB. String values, list lengths, sphere ranges and Boolean toggles
are checked before building the view. Revisions travel as strings to preserve
their full integer precision in JavaScript.

The live-data handler reads the revision before reloading room context and
after rendering. A changed revision causes one retry; continued changes return
409. Option query failures always propagate. `strict_reads()` uses a `ContextVar`
to propagate metadata and row read failures rather than returning a successful
empty fragment response.
Missing rooms return 404, denied access 403, invalid filters/CSRF 400 and failed
reads 503. Invalid CSRF also sets `reload_required`. Live-route responses use
`Cache-Control: no-store`.

[`room_live_updates.js`](../../static/room_live_updates.js) polls sequentially
every 60 seconds in visible tabs, pauses in hidden tabs and checks immediately
on return. Pending manual refresh uses a 1.5-second interval and a spinner.
Requests time out after 30 seconds. Failures back off to 120/240/300 seconds for
normal polling and at most 30 seconds while refresh is pending.

The browser replaces only changed rows by their IDs, maintains a visible row as
a scroll anchor and preserves horizontal scroll and unsaved filters. Dialogs
defer incoming changes. Own marking actions invalidate older responses before
requesting fresh data. The accepted revision advances only after a successful
DOM update. Access loss, missing rooms, maintenance and expired sessions use
normal navigation with `refresh` removed from the URL.

`room_filter_controls.js` initializes each Open/Marked or Collected filter form
once. It owns finder popout dismissal, local slot search, Mine/All selection,
quick apply and dirty styling. On `room-live-updated`, it refreshes finder
membership and updates its applied-state baseline only when the event permits
replacing inputs. The live controller retains snapshot, mutation, cancellation
and scroll ownership.

`room_summary_warning.js` initializes the warning present in a view once. It
uses the 1600 px breakpoint and the shared local-storage dismissal deadline for
seven days under `pasta.summaryWarningDismissedUntil`. A wide-to-narrow
transition resets dismissal. Storage failures are
handled locally, and both media-query listener APIs are supported. Templates own
warning markup, styling and whether the current summary mode renders it.

## Transactions and errors

`session_scope()` commits on successful exit, rolls back escaping exceptions
and closes the session. Room creation, settings, claims, markings and releases
publish their related data and revisions within their respective write
transactions. Helpers receiving a session reuse it instead of opening another
transaction for the same operation.

Read modules use bound query parameters and validated room identifiers.
Optional page metadata reads can return their documented empty fallbacks after
logged errors. Option query failures and strict live reads propagate errors.
Refresh status keeps missing rows distinct from read failures. Error behavior is
specific to each operation; commit failures may reach the caller where they are not handled
around the full transaction.

Aggregates, player-name resolution and detail reads can use separate sessions;
normal page rendering does not promise one shared snapshot. Live data uses its
revision check and bounded retry to detect intervening changes. Revision
publication is part of each visible write, including direct SQL changes that
must become visible in open browser tabs.

## Performance measurements

`performance.py` adapts [`shared/performance_metrics.py`](../../../shared/performance_metrics.py).
A `ContextVar` keeps phases, room IDs, SQL counts/durations and numeric workload
measurements local to each request. Request teardown clears the context.
Application setup registers SQLAlchemy event listeners from `performance.py` on
the database engine. They measure statements without exporting their SQL or values.

`record_job_requested` accepts keyword-only `room_id`, `job_type` and
`trigger_source` arguments. Job-request telemetry is buffered independently of
the domain transaction.
Request flags and room state control work; measurement events do not. Failed
telemetry enqueueing is logged without rejecting the user's room action.
`PERFORMANCE_METRICS_ENABLED`, `PERFORMANCE_REQUEST_SAMPLE_RATE` and
`PERFORMANCE_SLOW_REQUEST_MS` control collection and sampling. Stored request
measurements contain endpoint names and technical metrics, excluding room seeds,
filter values, Discord IDs and session data.
