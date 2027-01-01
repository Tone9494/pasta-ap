# Backend

This is the backend runtime reference. The frontend submits work through shared
PostgreSQL status and option fields. The backend generates room data, refreshes
checks, sends releases, synchronizes claims and archives rooms.

## Modules and startup

| Module | Responsibility |
| --- | --- |
| `main.py` | Refresh scheduling, release queue, cleanup and helper process management. |
| `worker_runtime.py` | Shutdown signals, PostgreSQL session ownership and reconnection. |
| `Generate_Room_Data.py` | Upload processing, tracker validation, reference data and shared check writes. |
| `archipelago_decoder.py` | Bounded decompression, restricted multidata decoding and in-memory room normalization. |
| `archi_client.py` | WebSocket connection and `LocationChecks` delivery for a finder slot. |
| `cheesy_sync.py` | Independent CheesyTracker claim synchronization. |
| `../shared/trackers.py` | Shared tracker host checks and backend URL helpers. |
| `../database/tracker_hosts.py` | Direct database lookups for additional tracker hosts. |
| `../shared/config.py` | Configuration loading and PostgreSQL URL conversion. |
| `../shared/atomic_files.py` | Same-directory temporary writes and atomic file replacement. |
| [`../shared/sync_intervals.py`](../shared/sync_intervals.py) | Tracker refresh, Cheesy sync, polling, supervision and recovery intervals. |
| `../shared/performance_metrics.py` | Asynchronous technical measurements. |

Start from the project root with `python backend/main.py`. Dependencies are in
[requirements.txt](../requirements.txt); backend code uses `requests`, `psycopg`
and `websockets`. Database setup and role permissions are in the
[database reference](../database/README.md).

## Worker ownership and shutdown

Run one main process per database. Each worker needs a dedicated PostgreSQL
session. Use a direct connection or session pooling. Transaction pooling cannot
preserve the session advisory locks across commits.

| Worker | Session lock | Behavior when occupied |
| --- | --- | --- |
| Main | `pasta:main:worker` | A duplicate startup exits with code 75 before spawning helpers. |
| Generator | `pasta:generator:worker` | Waits for the lock before inspecting abandoned rooms or consuming uploads. |
| Cheesy | `pasta:cheesy_sync:worker` | Waits for the lock before reading requests. |

The main process starts both helpers with its Python interpreter after verifying
shared storage and acquiring ownership. Each helper has its own database session.
An unexpected exit triggers a restart after 5, 10, 20, 40 and then 60 seconds
per attempt. Five minutes of uninterrupted runtime resets that helper's delay.

`SIGTERM` and `SIGINT` request shutdown and interrupt idle and restart waits.
Helpers also receive a stop request when the parent closes their input pipe or
exits unexpectedly. On shutdown the parent stops launching helpers, allows each
up to ten seconds to finish and kills and reaps any remaining child. A running
database or network operation can delay the main process until it returns.

## Configuration and tracker access

Configuration comes from project-root `env.txt`, then project-root `.env`, then
environment variables, with later sources taking precedence. Examples are in
`env.example.txt`. Normal application startup uses `env.txt`.

| Setting | Use |
| --- | --- |
| `DATABASE_URL` | Shared PostgreSQL database; accepts `postgresql://` and `postgresql+psycopg://`. |
| `DEV` | Defaults to `false`. True disables scheduled tracker refreshes, schedule initialization and timed Cheesy syncs. Manual and admin-open requests remain active. Queued releases can open WSS connections. |
| `PERFORMANCE_METRICS_ENABLED` | Enables technical measurements; defaults to `true`. |
| `PERFORMANCE_REQUEST_SAMPLE_RATE` | Shared frontend measurement setting; defaults to `0.10`. |
| `PERFORMANCE_SLOW_REQUEST_MS` | Shared frontend measurement setting; defaults to `750`. |

Each worker reuses its HTTP session and connects to PostgreSQL with a five-second
connection timeout. After connection loss the worker closes its session and
retries after 2, 5, 10, 20, 30 and then 60 seconds per attempt. A minute of
ownership resets the delay. Each new session checks shared storage and must
reacquire its own lock before taking more work. A reconnecting worker waits if
the previous session still holds the lock. Incompatible shared storage exits
with code 78. The main process retains cleanup and release retry deadlines
across reconnects. The external delivery caveat in [Releases](#releases) applies.

The primary tracker host is always allowed by
[`shared/trackers.py`](../shared/trackers.py). Every other host is checked against
`tracker_hosts` using the worker's existing database connection for each operation,
without a cache. Database lookup failures stop the operation before contacting
the tracker and follow the operation's existing failure handling. Release host
checks finish their database transaction before WebSocket communication.
Backend URL helpers require HTTPS tracker links, preserve tracker-ID case and build:

- `https://<host>/api/static_tracker/<tracker_uid>` for generation validation and archive totals.
- `https://<host>/api/tracker/<tracker_uid>` for collected checks and activity.
- `wss://<host>:<room_port>` for releases.

Tracker GET requests use a 30-second timeout without configured HTTP retries.
Frontend input handling is described in
[Tracker validation](../frontend/features/core/CORE.md#tracker-validation).

## Room generation

The generator creates `room_extracted_data/` and its `done/` and `failed/`
subdirectories. The frontend publishes complete original uploads in this shared
directory. PostgreSQL determines which rooms are eligible.

1. Select `new` rooms in pages of 50 ordered by `created_at, id`. Advance past
   the last pair on each page, including locked rooms and missing uploads.
   An empty poll uses one queue query. The idle wait is two seconds.
2. Lock one still-new room with `FOR UPDATE SKIP LOCKED`. Check for the regular
   file `room_<id>.archipelago` under that lock and commit `generating` before
   reading it.
3. Decode once with `archipelago_decoder.decode_room()`. The zlib output limit
   is 256 MiB. Empty, corrupt, truncated or oversized input and format versions
   above 3 fail before unpickling. The restricted loader permits the required
   `NetUtils` types, sets, frozensets and `collections.Counter`.
4. Compare each claimable player's game and location total with the static
   tracker. Use the same in-memory payload to construct rows, refresh reference
   data and write checks with PostgreSQL `COPY`, including `room_id` on every row.
   Normal slots have no initial alias. ItemLink groups use their name as the alias.
5. Commit `ready`, publish one view revision and schedule the first automatic
   refresh two minutes after generation. Archive the original upload in `done/`.

The decoder requires the first five positional fields of a serialized
`NetUtils.Hint`. Missing trailing fields use defaults. Fields beyond the ten
known positions are ignored after restricted decoding. Unknown pickle globals
are rejected even inside unused fields. Hints are excluded from generation data.

The decoder normalizes slots and ItemLink member sequences, validates location
entries and sphere collections, and reuses the decoded location and datapackage
dictionaries. Row construction accepts native tuples and lists for location values.

The decoder ignores individual `None` entries inside a finder's sphere location
collection. A sphere with no remaining IDs keeps its position. Invalid location
IDs and checks without a sphere mapping fail generation. If the upload lacks the
`spheres` field, preparation fails with the message “This Archipelago file is
too old. It does not contain sphere data.” Hint length does not affect this check.

Slot type 1 is claimable. Type 2 is an ItemLink group stored as non-claimable.
The generator reads each group's `group_members` list, resolves its slot IDs to
the newly inserted global `room_players.id` values and stores unique pairs in
`room_itemlink_members.group_player_id` and `member_player_id`. Each member must
reference a claimable player of the same game; malformed slot metadata, invalid
member lists and invalid member references fail generation. Empty groups are allowed.
Players and memberships commit together in the reference-data transaction.
Deleting players cascades to their memberships, including during a generation
retry or room cleanup.
Other types are logged and omitted from player creation. Numeric slot IDs identify
slots; display names need not be unique. Spheres start at 1, and each location
needs a sphere mapping.

Datapackages are shared by `(game, checksum)`. New packages receive complete
item/location mappings, including item code `-1` as `Nothing` when absent.
Existing IDs and texts remain unchanged; required missing IDs are appended with
empty text. Unique constraints, conflict-tolerant inserts and subsequent reads
coordinate concurrent creators. Package changes and room players commit in one
reference-data transaction. Reference data, room rows and status publication
have separate commits; the entire build is not one transaction. The database
schema contains the shared check table, indexes and resolved view.

Preparation and build failures set `failed` and `generation_error` only while
the room is `generating`. The worker locks and rechecks the room before writing
reference data and again before writing checks. A deletion request cancels the
remaining work. Deadlocks roll back the current transaction and retry the build
up to three times with exponential backoff and jitter. The worker reuses the
decoded payload and revalidates the tracker on each attempt.

The exclusive generator checks for interrupted work on acquiring its session
lock and at one-minute intervals between jobs. It skips locked room rows.
An abandoned `generating` room becomes `failed`. A `new` room at least ten
minutes old becomes `failed` when its original upload is missing under the row
lock. Storage access errors defer this check. A room admin can retry by uploading
the file again.

After the status commit, the worker locks the row again before atomically moving
the original to `done/` for `ready`, `stale` or `done`, or to `failed/` for
`failed`. A new upload in state `new` stays in the queue. A failed move or busy
row is retried during recovery without changing the room status or revision.
Each new generator session inspects remaining original filenames once to recover
interrupted moves. Regular polls query the database and recovery retries only
pending moves.

## Data and states

| Object | Contents |
| --- | --- |
| `tracked_rooms` | Active room identity, tracker link and lifecycle status. |
| `room_options` | Queue flags, collected count, revision, schedules, release settings and Cheesy tracker ID. |
| `room_players` | Numeric slots, claims, datapackage references, collected counters, activity timestamps and sphere limits. |
| `room_itemlink_members` | Global ItemLink group/member player ID pairs scoped to a room. |
| `fact_datapackages` / `fact_datapackage_entries` | Shared game/checksum packages and numeric item/location mappings. |
| `room_items` | Sphere, progression, player/item/location references, `check_status`, `checked_at`, `hinted` and `request_release`. |
| `room_items_view` | Resolved detail rows, names, aliases, numeric location codes, `checked_at` and dynamic `in_logic`. |
| `room_latest_player_activity` | Latest player activity timestamp per room. |
| `tracked_rooms_done` | Independent archive with completion/deletion status, `done_at` and `total_checks`. |

`hinted` records whether the Archipelago tracker has reported a hint for the
check. It defaults to `false`. The view displays empty mapping
texts as `Unknown Item (ID:<code>)` and `Unknown Location (ID:<code>)`.
Setup installs a partial refresh index on `(room_id, location_entry_id,
finder_player_id) WHERE check_status IS DISTINCT FROM 'Checked'`.

Setup also installs a partial index on `(room_id, receiver_player_id, sphere)`
where `(progression & 1) <> 0 AND check_status IS DISTINCT FROM 'Checked'`.
After copying checks, the generator calls `refresh_room_logic(room_id)` before
committing. For each player, every `Checked` copy covers the earliest uncovered
progression occurrence of the same item ID across direct receipts and ItemLink
groups. The calculation stores the first uncovered sphere and one blocking
item ID in `room_players.in_logic_sphere` and `in_logic_blocker_item_id`.
The views mark a check as `in_logic` when
its sphere is at or below the finder's limit. A null limit includes all
spheres. This rule also applies to collected checks. `checked_at` exposes
the stored confirmation time.

`Open` is open; `Filler` and `Bugged` are marked; `Release` and `Checked` appear as
collected. Tracker confirmation sets `Checked` and initializes a missing
`checked_at` using database time. Existing timestamps are preserved. Every status
other than `Checked`, including `Release`, prevents completion. See
[Check states and actions](../frontend/features/core/CORE.md#check-states-and-actions).

## Worker and refresh scheduling

[`shared/sync_intervals.py`](../shared/sync_intervals.py) defines durations as
Python `timedelta` values. PostgreSQL receives interval parameters directly.
Monotonic deadlines and process waits use seconds. Restart the affected
processes after changing an interval. Persisted refresh deadlines remain
in effect until the scheduler recalculates them.

Set the five `REFRESH_INTERVALS` durations in stage order. The persisted
counter reserves stage 5 for inactive rooms. `REFRESH_INACTIVE_THRESHOLD`
controls when a room qualifies for that stage and `REFRESH_INACTIVE_INTERVAL`
sets its refresh frequency. The first refresh after generation and the
follow-up after a release each have a separate delay.

The module also holds queue polling, helper monitoring, lock retry, database
reconnect, restart and write retry intervals. HTTP, WebSocket, database
operation and shutdown timeouts belong to their respective clients and
workers.

On a two-second cooldown, the worker attempts at most one eligible `delete` room
and one eligible `done` room, then processes signaled releases. Failed attempts
count toward each status's allowance. Rooms are selected by creation time and ID;
locked rows are skipped. A backlog is processed over multiple periodic cycles.

A failed cleanup rolls back and leaves the room queued. Its room ID and status
are excluded for 60 seconds after failure handling, allowing other eligible rooms
to proceed. Retry deadlines use a monotonic clock in worker-owned memory across
cycles. Expired entries are pruned and successful cleanup clears its entry.
Changing status uses that status's own retry eligibility. Restarting the worker
resets the deadlines and permits an immediate attempt. These limits bound the
number of attempts; individual HTTP calls, SQL statements and lock waits can
still delay a cycle.

Schedule initialization runs at most once every 60 seconds when `DEV=false`.
Each cycle then selects at most one refresh and starts the next cycle without
idle sleep if work was selected. Archive-total backfill processes up to five
rows in periodic cycles without a selected refresh.

Manual `request_update` flags take priority, ordered by `last_update` and room ID.
Automatic work selects the oldest due `next_auto_refresh_at` and room ID. Only
`ready` and `stale` rooms are eligible. Missing deadlines are initialized to the
current database time.

Refresh rejects missing or decreasing total check counts. An unchanged total
updates activity and skips the normal check import. Automatic refreshes also
reopen unconfirmed releases for reported slots. An increased total
processes only slots whose collected count increased, matching numeric
slot/location codes to stored player/location IDs in batches of 2,000. Slot
counts, activity and the room total are persisted in that order for increased
totals, including when no slot requires check-row processing or no matching
check row changes. Tracker totals determine whether checks are new.

Every valid manual and automatic refresh reads hints from the same tracker
response, including when the collected count is unchanged. The worker
deduplicates hints across players and ItemLink members by the hint's finder
slot and numeric location code. It resolves locations through the finder's
datapackage within the room. Both found and unfound hints set `hinted` to
`true`. Missing, malformed or partial hint lists never clear a flag.
Hints have no effect on check status, releases, sphere logic or scheduling.

After the refresh commits, the worker caches matched pairs by room and tracker
URL only for rooms whose resulting status is `ready`. A transition to `stale`
evicts the room. Stale rooms still synchronize hints with PostgreSQL and
rebuild their cache when they return to `ready`. Only uncached pairs reach
PostgreSQL. Unresolved pairs are retried when reported again.
The cache retains up to 512 rooms and 250,000 pairs in
total, evicting the least recently refreshed entries first. Larger individual
sets bypass caching. Reconnecting clears the cache, and successful cleanup
discards the room's entry. A cold cache checks all reported pairs and writes
only missing flags. The `tracker_hint_sync` phase measures the cache lookup
and database work for nonempty hint sets.

Each batch returns receiver and item IDs for all newly confirmed checks,
including Useful and Filler copies. The worker sends distinct pairs to
`refresh_room_logic` once after all batches and skips the call for an empty set.
For receivers and ItemLink members, a matching blocker triggers recalculation
from all stored checks. Multiple copies of the same item count individually.
If several items block the same sphere, the stored blocker can change while
the sphere stays fixed.

Check and hint writes, sphere limits, total/slot counters, activity, deadline, status and successful
manual-flag completion commit together. Automatic refreshes preserve manual
requests submitted during their HTTP call. Counter changes and reopened
checks publish a view revision. Completion cleanup belongs to the same refresh transaction.

`next_auto_refresh_at` stores the deadline; `auto_refresh_no_change_count` stores
the interval stage:

| Stage | Interval after completion |
| --- | --- |
| 0 | 4 minutes |
| 1 | 4 minutes |
| 2 | 8 minutes |
| 3 | 16 minutes |
| 4 | 30 minutes |
| 5 | 24 hours |

Fresh checks reset to stage 0 and `ready`. Automatic refreshes without new checks
advance through stages 1 to 4, capped at 4. Manual refreshes recalculate the
deadline from completion and retain the stage when no checks are new. Activity
at least 24 hours old selects stage 5 and `stale`. Stage 0 permits one short
unchanged follow-up after a release before returning to the daily stage.

Valid upstream timestamps take precedence over observation-time fallbacks.
Unplayed slots do not hide known old activity. Played slots without usable
timestamps and rooms without activity history use a conservative local time basis.
The status label does not independently determine the interval; `ready` and
`stale` support the same room operations.

Errors preserve the stage, successful update time, activity and status. Retry is
at least five minutes or the current stage interval after completion, whichever
is longer; an existing later deadline is preserved. Manual requests remain
independent of automatic deadlines.

HTTP 404 containing `This page is out of logic!` queues the matching active room
as `delete` and cancels the refresh. Other HTTP, network and JSON errors do not
queue deletion.

## Releases

`room_options.release_requested_by_discord_id` signals pending work. The worker
selects signaled active rooms and uses a session advisory lock named
`pasta:release:<room_id>` to serialize delivery for each room. Other release
workers skip an owned room. The lock is released after processing; closing the
database session also releases it.

A short transaction reloads the requester, credentials and requested checks in
`Open`, `Filler` or `Bugged`. Checks are grouped by finder player. No database
transaction or options-row lock spans the WebSocket communication. Each release
transaction uses a one-second lock timeout and five-second statement timeout.

The WebSocket client connects with slot name, game and room password. Its tag
contains the initiating admin's normalized Discord display name. On each
`Connected` response, the sender checks the player count before sending
deduplicated positive numeric location IDs in `LocationChecks`. Delivery
completes when the send returns. Tracker refresh confirms individual checks.

The frontend probe and backend sender each compare the room's claimable
`room_players` count with the player slots in `Connected.slot_info` (type 1).
This includes offline players and excludes spectators and ItemLink groups.
Missing or invalid slot data and count mismatches block the probe or stop the
remaining backend groups. Earlier successful sends retain their results.
This check catches many wrong ports. Rooms with matching counts and compatible
slot credentials can still belong to different seeds.

The complete client operation has a fixed 30-second timeout covering opening,
authentication and sending, including waiting for `Connected`. Unrelated packets
do not extend the deadline. Cancellation closes the socket with its ten-second
close timeout; cleanup can therefore extend elapsed time beyond 30 seconds.

`shared/archipelago_protocol.py` formats the normalized tag with the `pasta_`
prefix and the Connect payload.
The sender supplies its slot/game, password as received and UUID from
`uuid.getnode()`. The payload uses protocol version 0.7.6, items handling `0b111`
and `slot_data=True`. The shared builder performs no connections or identity/
password normalization. Sender packet parsing and WebSocket orchestration remain
with `archi_client.py`; frontend connection verification sends Connect only.

The result transaction rechecks the room's active status and tracker identity.
Successful selected rows become `Release`, preserving `Checked` states and
timestamps. A failed slot clears only its selected requests, keeps `Bugged` and
resets other eligible selected rows to `Open`. Ordinary slot failures allow
remaining groups to continue.
Requests added during delivery keep their flags and requester signal. The
options row is locked before a fresh pending-check query so a request committed
while the worker waits is also preserved.

At least one successful group resets stage 0 and schedules an automatic refresh
four minutes after completion, preserving room status and pending manual refresh.
Manual refreshes can move this deadline. Both refresh modes apply tracker
confirmations as `Checked`. Only a successful automatic refresh returns remaining
`Release` checks to `Open` for slots with reported location lists, even when the
total is unchanged. This does not queue another send. A failed refresh rolls
back check changes.

The worker clears the signal when no eligible checks remain pending. An empty
signal triggers no send. Missing or invalid ports (outside 1–65535),
invalid server addresses and invalid selected slot/game/location data finish
the selected requests as failed without opening a socket; checks remain
available for another release request.

Unexpected errors roll back database changes and retain pending work. Affected
rooms wait 60 seconds before retry; a queue-read failure delays release selection
for 60 seconds. These monotonic deadlines live in worker memory, survive its
cycles and reset on process restart. External sends are not rolled back by a
database failure and may be repeated on retry.

## Cheesy claim synchronization

The independent helper consumes `request_cheesy` for `ready` and `stale` rooms.
The session advisory lock `pasta:cheesy_sync:worker` permits one consumer
per database. Requested work takes priority and the idle worker checks for it
every two seconds. The worker uses an autocommit connection and holds no
business transaction during HTTP.

The [shared intervals](../shared/sync_intervals.py) define the following Cheesy schedule.

| Trigger | Eligibility |
| --- | --- |
| Manual button | Immediate, including during a failure pause. The first request can create a tracker. |
| Opening an admin section | Linked room with no successful sync in the last 15 minutes and no active failure pause. |
| Timed worker | Linked room due six hours after success for `ready` or 24 hours for `stale`. A failed attempt instead becomes due after 30 minutes. |

The timed worker plans up to twelve linked rooms per minute, prioritizing
unknown sync times and then the oldest successes. It leaves at least five
seconds between finishing one automatic attempt and starting the next.
Each candidate is rechecked against current status, tracker ID, request flag
and timestamps before setting the pending flag. Busy rows are skipped.
The pending flag and timestamps survive restarts. DEV disables timed selection.

The helper creates or reuses `cheesy_tracker_id`, persisting a created ID before
fetching claims. HTTP uses five-second connect and 30-second read timeouts.
Claimed entries match `games[].position` to slot IDs and require a valid
`effective_discord_user_id` and nonempty `effective_discord_username`. Only
claimable slots receive claims.

Unknown users are inserted with the supplied username; existing profiles are
preserved. Claims synchronize for all room visibility modes. Missing non-admin
follows are created only for public rooms, using the visibility locked during
the write transaction. Existing follows and admin roles are preserved. Link-only
rooms allow manual following through a direct room link; private room access
remains restricted to room admins. Claims, eligible follows, a revision for
changed claims, `last_cheesy_sync_at`, clearing `cheesy_retry_after` and
completing the pending flag commit together. A successful sync advances the
timestamp even if no claim changes. Valid Cheesy assignments override local
claims. Invalid or unclaimed entries leave existing claims untouched.
A response without a games list fails the sync. Room status is preserved.

Writes lock affected players in ID order and revalidate room identity/status and
the options flag using NOWAIT. Local lock/statement timeouts are one and five
seconds. Lock/deadlock conflicts retry the cached payload up to three attempts.
Failure or cancellation clears the flag separately. Failure preserves the last
success and sets `cheesy_retry_after` to 30 minutes after failure. Concurrent
requests can share the running operation. Process interruption can leave a request for restart processing, and
an interrupted external tracker creation can be repeated.

## Completion and deletion

Cleanup archives completed rooms and rooms queued as `done` or `delete`, deletes
only `room_items` rows with the selected `room_id`, then removes followers,
options, players and the active room. Shared tables and views stay installed.
These steps commit together; errors roll them back. The two shared player foreign
keys enforce same-room references.

The archive has no primary, foreign, unique or check constraints. Cleanup ensures
the archive table exists. `done_at` records archival time. `total_checks` is the
sum of positive static-tracker location totals, or 0 when data cannot be fetched
or parsed. Archived rows with null totals are filled during idle maintenance
using the same rule.

## Observability

`performance_jobs` records `prepare_upload`, `generate`, `refresh`, `release`,
`cheesy_sync`, `delete`, `archive` and `backfill`. A `run_token` associates
start/finish events. Missing observed requests have `request_count=0` and unknown
queue/total times represented by `NULL`.

Automatic refresh measurements are emitted on completion: successful runs are
stored when `execution_ms > 5000`; failed/cancelled runs are stored at any duration.
Manual refreshes and other jobs emit start/finish events. Stored automatic
refreshes cannot establish overall counts, failure rates or latency distributions.

Refresh phases separate HTTP, JSON, payload processing, slot lookup, batch
preparation, check SQL, sphere limit updates (`tracker_logic_update_sql`)
and metadata. Completion checking, scheduling and commit are
measured separately. Parent and nested durations must not be added. Check-update
SQL totaling at least one second produces one log with room ID, job token,
database backend PID, batch/pair counts, SQL times and changed row count. A log
before commit does not establish transaction success.

A bounded asynchronous writer uses separate connections, a 250 ms lock timeout
and a 1,000 ms statement timeout. Each batch acquires distinct job-correlation
locks in sorted order before writing its events in their original order. The
batch commits once; any lock or SQL failure aborts the batch transaction.
Measurement failures drop diagnostics without
failing application work. Measurements contain controlled labels and timings,
without payloads, credentials or SQL parameters.
