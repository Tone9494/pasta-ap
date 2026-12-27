# Database

## Scope and modules

`db.py` loads `DATABASE_URL` through `shared/config.py`, creates the SQLAlchemy
engine/session factory, provides `session_scope()` and verifies shared storage
before ORM initialization through `init_db()`. SQL scripts define database objects.

`models.py` contains tracker host, user, room, follower, options, datapackage, check and
performance models. The independent `tracked_rooms_done` archive and
`website_options` use table metadata without ORM classes. `room_tables.py` provides pure
`master_table_name(room_id)` and `master_view_name(room_id)` helpers for the fixed
shared names. Every query must bind `room_id` explicitly. Its startup check
verifies that the configured database provides the expected shared check storage.

The root-level `database` package provides these modules independently of the
frontend. During application setup, `frontend/features/core/performance.py`
registers SQLAlchemy event listeners on the engine to record statement counts
and monotonic timings during measured requests. SQL text and parameters are not
exported to measurements.

## Setup

Run the current setup scripts in order:

1. `scripts/01_create_db_tables.sql`: tables, columns, defaults, the activity view and the resolved check view.
2. `scripts/02_create_db_constraints.sql`: primary, foreign, unique and check constraints.
3. `scripts/03_create_db_indexes.sql`: indexes, including uniqueness for queued performance jobs.
4. `scripts/04_grant_app_user_privileges.sql`: privileges for the application role named in the script.

The scripts define the tables, views, constraints, indexes and application-role
privileges used by the application.

## Shared objects

| Object | Purpose |
| --- | --- |
| `tracker_hosts` | Additional allowed tracker hostnames, read directly for each operation. |
| `discord_users` | Discord ID, global name, username and room-creation permission. |
| `tracked_rooms` | Seed, tracker link, creator, name, creation time and lifecycle status. |
| `tracked_rooms_done` | Independent archive with `done_at` and `total_checks`, without primary/foreign/unique/check constraints. |
| `website_options` | Maintenance flag, finish time, reason and a superuser ID field. |
| `room_followers` | Per-room follow and admin membership. |
| `room_options` | View revision, presentation/visibility, synchronization requests, scheduling, release settings and Cheesy tracker identity. |
| `room_players` | Numeric slots, aliases, games, datapackages, claim ownership and tracker counters/activity. |
| `room_itemlink_members` | ItemLink group-to-player membership using global `room_players.id` references within the same room. |
| `fact_datapackages` | Shared `(game, checksum)` package identity. |
| `fact_datapackage_entries` | Numeric item/location codes and mapping texts per package. |
| `room_items` / `room_items_view` | Shared checks keyed by `(room_id,id)` and resolved detail rows including `room_id`. |
| `room_latest_player_activity` | Latest player activity per room. |
| `performance_jobs` / `performance_requests` | Technical background-job and frontend-request measurements. |

Numeric `player_slot_id` is the stable slot identity within a room; slot names
need not be unique. ItemLink slots are visible but not claimable. Backend check
storage, generation and writes are specified in
[Backend](../backend/BACKEND_OVERVIEW.md).

## Check storage

`room_items` stores `room_id`, `id`, `sphere`, `progression`, `checked_at`,
`check_status`, `hinted`, `request_release` and the four player/item/location
references. Check IDs may repeat across rooms; the primary key is `(room_id,id)`.
New IDs use a shared BIGINT identity sequence. Finder and receiver have composite
foreign keys to `room_players(room_id,id)` with `ON DELETE CASCADE`; item/location
references use `ON DELETE RESTRICT`. The room-specific item and location indexes
start with `room_id` and complement the single-column reference indexes.
The metadata index keys `(room_id, sphere, check_status, progression)`
and includes `finder_player_id` and `receiver_player_id` to cover sphere counts
and player filter options. Room deletion removes its check rows before its
players. Repeated deletions and updates rely on ordinary PostgreSQL autovacuum
and analyze maintenance for the shared table.

## ItemLink membership

`room_itemlink_members` stores one row per `(room_id, group_player_id,
member_player_id)`. Both player references are BIGINT and have composite foreign
keys to `room_players (room_id, id)` with `ON DELETE CASCADE`, preventing
references across rooms. A check constraint prevents self-membership. The primary
key supports group lookup; `(room_id, member_player_id, group_player_id)` indexes the
reverse lookup. Membership is independent of Discord claims and display names.
The generator validates that each member is a claimable player of the group's
game and deduplicates repeated member IDs.

Players and memberships are saved in the same reference-data transaction.
`room_players (room_id, id)` has a unique constraint for these foreign keys.
Room generation resolves Archipelago slot IDs to the newly inserted player IDs
before writing memberships. Rebuilding a room recreates its player IDs and
memberships together.


## Tracker hosts

`tracker_hosts.hostname` is a `VARCHAR(253)` primary key. Its check constraint
requires lowercase DNS hostnames without a scheme, port, path, wildcard or
surrounding whitespace. The primary tracker host is always permitted by the
application, independently of this table. New installations start with an empty
table; an administrator adds any additional hosts appropriate for that deployment.

The application role needs only `SELECT` on this table. Administration uses a
separate database account. Insert a hostname to allow it and delete its row to
block it. Each operation checks the database without caching, so committed
changes apply to subsequent operations in every process. Blocking a host also
prevents refreshes and releases for existing rooms on that host; stored room
pages remain available. Database failures do not grant host access.

## Options and visibility

`room_options.view_revision` is a nonnegative BIGINT with default 0. Relevant
visible changes increment it in the business transaction. Status polling reads
it by room key. See [Live updates](../frontend/features/core/CORE.md#live-updates).

`next_auto_refresh_at` is nullable TIMESTAMPTZ; null means not scheduled.
`auto_refresh_no_change_count` is a non-null integer with default 0 constrained
to 0 through 5. A partial deadline index covers non-manual rows with a deadline.
Scheduling behavior is defined in
[Backend scheduling](../backend/BACKEND_OVERVIEW.md#worker-and-refresh-scheduling).

`request_update` and `request_cheesy` signal independent synchronization work.
`last_cheesy_sync_at` stores the last successful Cheesy synchronization and
`cheesy_retry_after` stores a failure retry deadline. Both are nullable
TIMESTAMPTZ columns. The partial `idx_room_options_cheesy_schedule` index
orders linked, non-pending rooms by last success (unknown first) and room ID.
See [Cheesy scheduling](../backend/BACKEND_OVERVIEW.md#cheesy-claim-synchronization).

`release_requested_by_discord_id` signals pending releases and identifies the
requesting admin. Options also hold tracker IDs, collected totals, passwords,
port, release permissions and presentation settings.

`user_summary_mode` is non-null, defaults to `standard` and accepts `standard`,
`group_spheres` or `hidden`. `minimal_sphere_shown` stores the configured minimum
sphere. Optional admin columns use the `show_column_*` flags.

| Visibility | `is_private` | `is_link_only` | Tracker input | Direct room link |
| --- | --- | --- | --- | --- |
| Public | false | false | Allowed | Allowed |
| Link only | false | true | Blocked | Allowed |
| Private | true | false | Admins only | Admins only |

Both visibility flags default to false. `ck_room_options_visibility` prevents
both being true. Follows store access through the room identity. Route-level
permission rules are documented in [Frontend Core](../frontend/features/core/CORE.md).

## Frontend access

Core modules own SQL through `session_scope()`. Detail readers select up to 5,000
checks from the base table with all filters and ordering applied. Player-name
filters resolve matching IDs within the room. Fields needed for sorting are
resolved before this materialized limit; remaining display fields are resolved
afterward in the same statement.
Datapackage entry lookups use correlated primary-key access. Metadata, spheres,
counts and roundup also read the base table; shared sphere rows are reused for
summary and automatic display limits. Metadata resolves names
in a separate session after aggregation. Ordinary page loads do not guarantee
one shared snapshot across these reads. Live data checks revision before and
after reading and retries a concurrently changed snapshot at most once.

Claims and filler prerequisites reuse the caller's session. Settings, follows,
claims, synchronization flags and release requests publish their relevant changes
transactionally. See [Frontend Core](../frontend/features/core/CORE.md) for ownership and permissions.

## Check fields and metrics

`check_status TEXT DEFAULT 'Open'` is nullable, without an enum, check constraint
or length limit. Unknown/null states do not appear in the frontend check tabs and
prevent completion; tracker confirmation can set them to `Checked`.
`checked_at TIMESTAMPTZ` is nullable with no default. Its first backend
confirmation time is preserved by subsequent actions and exposed directly in
`room_items_view`.
[Check states and actions](../frontend/features/core/CORE.md#check-states-and-actions) defines the
frontend behavior. The schema includes the shared view and indexes.

The resolved view includes a dynamic Boolean `in_logic` for every check. Each
finder's inclusive sphere limit is the earliest sphere containing a progression
item it has not received, including items addressed to its ItemLink groups.
Progression is identified by `(progression & 1) <> 0`; only `Checked` confirms
receipt. A finder with no missing relevant progression has all its checks in
logic. All stored spheres follow the same rule. The view includes every check,
including collected checks, and exposes `in_logic` as its final column.

A partial index on `(room_id, receiver_player_id, sphere)` is installed where
`(progression & 1) <> 0 AND check_status IS DISTINCT FROM 'Checked'` for
receiver-level aggregation. The view aggregates from the shared table by room
and then applies ItemLink memberships. It requires complete membership data
using global player IDs.

Performance room IDs have no foreign keys. Request details are nullable. Jobs
permit `request_count=0` when no request was observed; missing queue/total times
are `NULL`. One queued row per non-null room/job type is allowed, while multiple
running executions are valid. See
[Performance observability](../PERFORMANCE_OBSERVABILITY.md) for measurement rules.
