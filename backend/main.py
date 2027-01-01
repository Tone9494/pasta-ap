import asyncio
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Iterator, NotRequired, TypedDict
from typing import Any

import requests

import psycopg
from psycopg import sql


BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend import archi_client, worker_runtime

from shared import sync_intervals as intervals
from shared.config import get_database_url as get_shared_database_url
from shared.config import load_config, to_bool
from shared.performance_metrics import JobMeasurement, get_performance_metrics
from shared.trackers import build_ap_server_url as _build_ap_server_url
from shared.trackers import build_static_tracker_api_url as _build_static_tracker_api_url_from_tracker_link
from shared.trackers import build_tracker_api_url as _build_tracker_api_url_from_tracker_link

logger = logging.getLogger("backend.main")
PERFORMANCE_METRICS = get_performance_metrics()
ROOM_DATA_GENERATOR_SCRIPT = BASE_DIR / "Generate_Room_Data.py"
HELPER_STOP_TIMEOUT_SECONDS = 10
CHEESY_SYNC_SCRIPT = BASE_DIR / "cheesy_sync.py"
MAIN_WORKER_LOCK_NAME = "pasta:main:worker"
AUTO_REFRESH_DAILY_STAGE = 5
HINT_CACHE_MAX_ROOMS = 512
HINT_CACHE_MAX_PAIRS = 250_000

# One refresh worker owns the last committed tracker URL and finder/location pairs.
_HintSnapshot = tuple[str, set[tuple[int, int]]]
_hint_cache: OrderedDict[int, _HintSnapshot] = OrderedDict()


class ReleaseRequestError(RuntimeError):
    """The selected release cannot be sent with its stored prerequisites."""


class ApiRequestError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        method: str,
        url: str,
        status_code: int | None = None,
        room_deleted: bool = False,
    ) -> None:
        super().__init__(message)
        self.method = method
        self.url = url
        self.status_code = status_code
        self.room_deleted = room_deleted

    @property
    def status_text(self) -> str:
        if self.status_code is None:
            return "no_response"
        return str(int(self.status_code))


class _ReleaseRequest(TypedDict):
    player_count: int
    requested_by: str
    room_port: int | None
    room_password: str
    tracker_link: str


class _TrackerRefreshResult(TypedDict):
    updated_rows: int
    new_checks: bool
    changed_slots: set[int]
    activity_timers: dict[int, datetime]
    location_counts: dict[int, int]
    hint_snapshot: NotRequired[_HintSnapshot]


class _ReleaseRow(TypedDict):
    id: int
    finder_player_id: int
    finder_name: str
    finder_game: str
    location_code: int


class _HelperRunner:
    """One thread owns the child, including termination and reaping."""

    def __init__(self, script: Path, stop: threading.Event) -> None:
        self._script = script
        self._stop = stop
        self._thread = threading.Thread(target=self._thread_main, name=f"{script.stem}-runner")

    def start(self) -> None:
        self._thread.start()

    def join(self) -> None:
        if self._thread.is_alive():
            self._thread.join()

    def _run_once(self) -> int:
        with subprocess.Popen(
            [sys.executable, str(self._script), "--supervised"],
            cwd=str(self._script.parent),
            stdin=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            logger.info("Started %s pid=%s.", self._script.name, process.pid)
            while process.poll() is None and not self._stop.wait(intervals.HELPER_MONITOR_INTERVAL.total_seconds()):
                pass
            if process.poll() is None:
                process.stdin.close()
                try:
                    process.wait(timeout=HELPER_STOP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    logger.warning("Stopping unresponsive %s pid=%s.", self._script.name, process.pid)
                    process.kill()
            return process.wait()

    def _thread_main(self) -> None:
        failures = 0
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                code = self._run_once()
            except OSError:
                logger.exception("Could not start or supervise %s.", self._script.name)
                code = None
            if self._stop.is_set():
                return
            if time.monotonic() - started >= intervals.HELPER_RESTART_RESET.total_seconds():
                failures = 0
            delays = intervals.HELPER_RESTART_DELAYS
            delay = delays[min(failures, len(delays) - 1)].total_seconds()
            failures += 1
            logger.error(
                "%s exited unexpectedly (code=%s, consecutive failures=%d). Restarting in %ds.",
                self._script.name, code, failures, delay,
            )
            self._stop.wait(delay)


def _load_backend_config() -> dict[str, str]:
    return load_config({"DEV": "false"}, PROJECT_ROOT)

BACKEND_CONFIG = _load_backend_config()
DEV = to_bool(BACKEND_CONFIG["DEV"])

def get_database_url() -> str:
    return get_shared_database_url(for_psycopg=True, project_root=PROJECT_ROOT)

def _claim_next_cleanup_room(
    connection: psycopg.Connection,
    room_status: str,
    excluded_room_ids: list[int],
) -> int | None:
    if room_status not in {"delete", "done"}:
        raise ValueError(f"Unsupported cleanup status: {room_status}")
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT id
            FROM tracked_rooms
            WHERE room_status = %s
              AND NOT (id = ANY(%s::BIGINT[]))
            ORDER BY created_at ASC, id ASC
            LIMIT 1
            FOR UPDATE SKIP LOCKED
            """,
            (room_status, excluded_room_ids),
        )
        row = cur.fetchone()
        if not row:
            connection.commit()
            return None
        return int(row[0])


def _api_get_json(
    url: str,
    session: requests.Session | None = None,
    *,
    measurement: JobMeasurement | None = None,
) -> Any:
    http = session or requests
    with measurement.phase("tracker_http_request") if measurement else nullcontext():
        try:
            response = http.get(url, timeout=30)
        except requests.RequestException as exc:
            raise ApiRequestError(
                f"Failed to fetch API JSON: {url}",
                method="GET",
                url=url,
            ) from exc

        try:
            response.raise_for_status()
        except requests.RequestException as exc:
            raise ApiRequestError(
                f"Failed to fetch API JSON: {url} (status={response.status_code})",
                method="GET",
                url=url,
                status_code=int(response.status_code),
                room_deleted=(
                    response.status_code == 404
                    and "This page is out of logic!" in response.text
                ),
            ) from exc

    with measurement.phase("tracker_json_decode") if measurement else nullcontext():
        try:
            return response.json()
        except ValueError as exc:
            raise RuntimeError(f"Invalid JSON response from API: {url}") from exc

def _extract_total_checks_from_static_tracker_payload(payload: dict) -> int:
    raw_player_locations_total = payload.get("player_locations_total") or []
    if not isinstance(raw_player_locations_total, list):
        return 0

    total_checks = 0
    for entry in raw_player_locations_total:
        if not isinstance(entry, dict):
            continue
        raw_total_locations = entry.get("total_locations")
        if raw_total_locations is None:
            continue
        try:
            total_locations = int(raw_total_locations)
        except (TypeError, ValueError):
            continue
        if total_locations > 0:
            total_checks += total_locations
    return total_checks


def _fetch_total_checks_from_tracker_link(
    tracker_link: str,
    http_session: requests.Session | None = None,
    *,
    connection: psycopg.Connection | None = None,
) -> int:
    static_api_url = _build_static_tracker_api_url_from_tracker_link(
        str(tracker_link or "").strip(), connection=connection,
    )
    if not static_api_url:
        return 0
    try:
        payload = _api_get_json(static_api_url, session=http_session)
    except Exception:
        logger.warning("Could not fetch total checks from static tracker API.", exc_info=True)
        return 0
    if not isinstance(payload, dict):
        return 0
    return _extract_total_checks_from_static_tracker_payload(payload)


def _extract_checked_location_pairs_from_tracker_payload(
    tracker_payload: dict,
    allowed_player_slot_ids: set[int] | None = None,
) -> list[tuple[int, int]]:
    raw_player_checks_done = tracker_payload.get("player_checks_done") or []
    entries: list = []
    if isinstance(raw_player_checks_done, list):
        entries = raw_player_checks_done
    elif isinstance(raw_player_checks_done, dict):
        entries = list(raw_player_checks_done.values())

    pairs: set[tuple[int, int]] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_player = entry.get("player")
        raw_locations = entry.get("locations")
        if raw_player is None or not isinstance(raw_locations, list):
            continue
        try:
            player_slot_id = int(raw_player)
        except (TypeError, ValueError):
            continue
        if allowed_player_slot_ids is not None and player_slot_id not in allowed_player_slot_ids:
            continue
        for raw_location in raw_locations:
            try:
                location_code = int(raw_location)
            except (TypeError, ValueError):
                continue
            pairs.add((player_slot_id, location_code))
    return list(pairs)


def _extract_hint_pairs(groups: object) -> set[tuple[int, int]]:
    pairs: set[tuple[int, int]] = set()
    if not isinstance(groups, list):
        return pairs
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hints"), list):
            continue
        for hint in group["hints"]:
            # The enclosing player may be a receiver or an ItemLink member.
            if not isinstance(hint, list) or len(hint) < 5:
                continue
            finder, location = hint[1], hint[2]
            if type(finder) is not int or not 0 < finder < 2**31:
                continue
            if type(location) is not int or not -(2**63) <= location < 2**63:
                continue
            pairs.add((finder, location))
    return pairs


def _cache_tracker_hints(room_id: int, snapshot: _HintSnapshot | None, *, room_status: str | None) -> None:
    if room_status != "ready":
        _hint_cache.pop(room_id, None)
        return
    if snapshot is None:
        return
    _hint_cache.pop(room_id, None)
    size = len(snapshot[1])
    if not size or size > HINT_CACHE_MAX_PAIRS:
        return
    total = size + sum(len(pairs) for _, pairs in _hint_cache.values())
    while len(_hint_cache) >= HINT_CACHE_MAX_ROOMS or total > HINT_CACHE_MAX_PAIRS:
        _, (_, evicted) = _hint_cache.popitem(last=False)
        total -= len(evicted)
    _hint_cache[room_id] = snapshot


def _sync_tracker_hints(
    connection: psycopg.Connection, room_id: int, api_url: str, pairs: set[tuple[int, int]],
) -> _HintSnapshot:
    cached = _hint_cache.get(room_id)
    known = cached[1] if cached and cached[0] == api_url else set()
    pending = pairs - known
    if not pending:
        return api_url, known

    slots, locations = zip(*pending)
    with connection.cursor() as cur:
        cur.execute(
            """
                WITH matched AS MATERIALIZED (
                    SELECT m.id, m.hinted, h.slot, h.location
                    FROM unnest(%s::integer[], %s::bigint[]) AS h(slot, location)
                    JOIN room_players f ON f.room_id = %s AND f.player_slot_id = h.slot
                    JOIN fact_datapackage_entries loc ON loc.datapackage_id = f.datapackage_id
                        AND loc.entry_kind = 'location' AND loc.entry_code = h.location
                    JOIN room_items m ON m.room_id = f.room_id AND m.finder_player_id = f.id
                        AND m.location_entry_id = loc.id
                ), updated AS (
                    UPDATE room_items m SET hinted = TRUE
                    FROM matched
                    WHERE m.room_id = %s AND m.id = matched.id
                      AND NOT matched.hinted AND NOT m.hinted
                )
                SELECT slot, location FROM matched
            """,
            (list(slots), list(locations), room_id, room_id),
        )
        # Include existing flags on a cold start, but retry unresolved pairs.
        return api_url, known.union(cur.fetchall())


def _extract_collected_location_counts_from_tracker_payload(tracker_payload: dict) -> dict[int, int]:
    raw_player_checks_done = tracker_payload.get("player_checks_done") or []
    entries: list = []
    if isinstance(raw_player_checks_done, list):
        entries = raw_player_checks_done
    elif isinstance(raw_player_checks_done, dict):
        entries = list(raw_player_checks_done.values())

    counts_by_player_slot: dict[int, int] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_player = entry.get("player")
        raw_locations = entry.get("locations")
        if raw_player is None or not isinstance(raw_locations, list):
            continue
        try:
            player_slot_id = int(raw_player)
        except (TypeError, ValueError):
            continue

        # An unreadable location list cannot safely confirm or reopen this slot.
        try:
            location_codes = {int(raw_location) for raw_location in raw_locations}
        except (TypeError, ValueError):
            continue
        counts_by_player_slot[player_slot_id] = len(location_codes)
    return counts_by_player_slot


def _parse_tracker_http_datetime(raw_value: object) -> datetime | None:
    raw_text = str(raw_value or "").strip()
    if not raw_text:
        return None
    try:
        parsed = parsedate_to_datetime(raw_text)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _extract_activity_timers_from_tracker_payload(tracker_payload: dict) -> dict[int, datetime]:
    raw_activity_timers = tracker_payload.get("activity_timers") or []
    entries: list = []
    if isinstance(raw_activity_timers, list):
        entries = raw_activity_timers
    elif isinstance(raw_activity_timers, dict):
        entries = list(raw_activity_timers.values())

    timers_by_player_slot: dict[int, datetime] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        raw_player = entry.get("player")
        if raw_player is None:
            continue
        try:
            player_slot_id = int(raw_player)
        except (TypeError, ValueError):
            continue
        parsed_time = _parse_tracker_http_datetime(entry.get("time"))
        if parsed_time is None:
            continue
        previous = timers_by_player_slot.get(player_slot_id)
        if previous is None or parsed_time > previous:
            timers_by_player_slot[player_slot_id] = parsed_time
    return timers_by_player_slot


def _count_collected_locations(location_counts_by_slot: dict[int, int]) -> int:
    if not location_counts_by_slot:
        return 0
    return sum(max(0, int(location_count)) for location_count in location_counts_by_slot.values())


def _get_changed_player_slots_from_collected_location_counts(
    connection: psycopg.Connection,
    room_id: int,
    location_counts_by_slot: dict[int, int],
) -> set[int]:
    if not location_counts_by_slot:
        return set()

    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT player_slot_id, tracker_collected_locations
            FROM room_players
            WHERE room_id = %s
            """,
            (int(room_id),),
        )
        rows = cur.fetchall()

    stored_by_slot: dict[int, int] = {}
    for row in rows:
        slot_id = int(row[0])
        try:
            stored_by_slot[slot_id] = int(row[1] or 0)
        except (TypeError, ValueError):
            stored_by_slot[slot_id] = 0

    changed_slots: set[int] = set()
    for slot_id, new_count in location_counts_by_slot.items():
        previous_count = stored_by_slot.get(int(slot_id), 0)
        if int(new_count) > previous_count:
            changed_slots.add(slot_id)
    return changed_slots


def _persist_room_collected_location_counts(
    connection: psycopg.Connection,
    room_id: int,
    location_counts_by_slot: dict[int, int],
) -> None:
    if not location_counts_by_slot:
        return

    pairs = sorted(location_counts_by_slot.items(), key=lambda row: row[0])
    with connection.cursor() as cur:
        placeholders = sql.SQL(", ").join([sql.SQL("(%s, %s)")] * len(pairs))
        params: list[object] = []
        for slot_id, location_count in pairs:
            params.extend([int(slot_id), int(location_count)])
        cur.execute(
            sql.SQL(
                """
                UPDATE room_players AS p
                SET tracker_collected_locations = GREATEST(
                    p.tracker_collected_locations,
                    v.location_count
                )
                FROM (VALUES {values}) AS v(player_slot_id, location_count)
                WHERE p.room_id = %s
                  AND p.player_slot_id = v.player_slot_id
                """
            ).format(values=placeholders),
            [*params, int(room_id)],
        )


def _persist_room_activity_timers(
    connection: psycopg.Connection,
    room_id: int,
    activity_timers_by_slot: dict[int, datetime],
) -> None:
    if not activity_timers_by_slot:
        return

    pairs = sorted(activity_timers_by_slot.items(), key=lambda row: row[0])
    with connection.cursor() as cur:
        placeholders = sql.SQL(", ").join([sql.SQL("(%s, %s)")] * len(pairs))
        params: list[object] = []
        for slot_id, activity_time in pairs:
            params.extend([int(slot_id), activity_time])
        cur.execute(
            sql.SQL(
                """
                UPDATE room_players AS p
                SET last_tracker_activity_at = CASE
                    WHEN p.last_tracker_activity_at IS NULL
                      OR v.activity_time > p.last_tracker_activity_at
                    THEN v.activity_time
                    ELSE p.last_tracker_activity_at
                END
                FROM (VALUES {values}) AS v(player_slot_id, activity_time)
                WHERE p.room_id = %s
                  AND p.player_slot_id = v.player_slot_id
                """
            ).format(values=placeholders),
            [*params, int(room_id)],
        )


def _persist_room_collected_locations(
    connection: psycopg.Connection,
    room_id: int,
    collected_locations: int,
) -> None:
    with connection.cursor() as cur:
        cur.execute(
            """
            UPDATE room_options
            SET collected_locations = %s,
                view_revision = view_revision + 1
            WHERE room_id = %s
            """,
            (max(0, int(collected_locations)), int(room_id)),
        )

def _update_tracker_checked_rows(
    connection: psycopg.Connection,
    room_id: int,
    values: list[tuple[int, int]],
    *,
    measurement: JobMeasurement,
) -> int:
    updated_total = 0
    changed_receipts: set[tuple[int, int]] = set()
    batch_size = 2000
    sql_batch_count = 0
    sql_total_ns = 0
    sql_max_batch_ns = 0
    try:
        with connection.cursor() as cur:
            for start in range(0, len(values), batch_size):
                with measurement.phase("tracker_batch_prepare"):
                    batch = values[start : start + batch_size]
                    placeholders = sql.SQL(", ").join([sql.SQL("(%s, %s)")] * len(batch))
                    params = [item for row in batch for item in row]
                    statement = sql.SQL(
                        """
                        UPDATE room_items AS m
                        SET checked_at = COALESCE(m.checked_at, clock_timestamp()),
                            check_status = 'Checked'
                        FROM (VALUES {values}) AS v(player_slot_id, location_code)
                        JOIN room_players finder
                          ON finder.room_id = %s
                         AND finder.player_slot_id = v.player_slot_id
                        JOIN fact_datapackage_entries location_entry
                          ON location_entry.datapackage_id = finder.datapackage_id
                         AND location_entry.entry_kind = 'location'
                         AND location_entry.entry_code = v.location_code
                        WHERE m.room_id = finder.room_id
                          AND m.finder_player_id = finder.id
                          AND m.location_entry_id = location_entry.id
                          AND m.check_status IS DISTINCT FROM 'Checked'
                        RETURNING m.receiver_player_id, m.item_entry_id
                        """
                    ).format(values=placeholders)
                sql_batch_count += 1
                sql_start_ns = time.perf_counter_ns()
                try:
                    with measurement.phase("tracker_check_update_sql"):
                        cur.execute(statement, [*params, int(room_id)])
                finally:
                    elapsed_ns = time.perf_counter_ns() - sql_start_ns
                    sql_total_ns += elapsed_ns
                    sql_max_batch_ns = max(sql_max_batch_ns, elapsed_ns)
                if cur.rowcount > 0:
                    updated_total += cur.rowcount
                    changed_receipts.update(cur.fetchall())

            # Use the final state of every batch before publishing the room revision.
            if changed_receipts:
                with measurement.phase("tracker_logic_update_sql"):
                    receivers, items = zip(*sorted(changed_receipts))
                    cur.execute(
                        "SELECT refresh_room_logic(%s, %s::bigint[], %s::bigint[])",
                        (int(room_id), list(receivers), list(items)),
                    )
    finally:
        if sql_total_ns >= 1_000_000_000:
            logger.warning(
                "Slow refresh check UPDATE: room_id=%s run_token=%s backend_pid=%s "
                "pairs=%s batches=%s sql_total_ms=%s sql_max_batch_ms=%s updated_rows=%s",
                room_id,
                getattr(measurement, "run_token", None),
                getattr(getattr(connection, "info", None), "backend_pid", None),
                len(values),
                sql_batch_count,
                sql_total_ns // 1_000_000,
                sql_max_batch_ns // 1_000_000,
                updated_total,
            )
    return updated_total


def _reopen_unconfirmed_releases(
    connection: psycopg.Connection, room_id: int, reported_slots: list[int],
) -> int:
    # A partial tracker response cannot disprove a release for an omitted slot.
    with connection.cursor() as cur:
        cur.execute(
            """
                UPDATE room_items AS m SET check_status = 'Open'
                FROM room_players finder
                WHERE m.room_id = %s AND m.check_status = 'Release'
                  AND m.request_release = FALSE
                  AND finder.room_id = m.room_id AND finder.id = m.finder_player_id
                  AND finder.player_slot_id = ANY(%s)
            """,
            (room_id, reported_slots),
        )
        return cur.rowcount


def _mark_checked_from_tracker_api(
    connection: psycopg.Connection,
    room_id: int,
    tracker_link: str,
    tracker_uid: str = "",
    previous_collected_locations: int = 0,
    http_session: requests.Session | None = None,
    *,
    measurement: JobMeasurement,
    commit: bool = True,
    automatic: bool = False,
) -> _TrackerRefreshResult:
    api_url = _build_tracker_api_url_from_tracker_link(
        tracker_link, tracker_uid=tracker_uid, connection=connection,
    )
    if not api_url:
        raise RuntimeError(f"Invalid tracker link for room_id={room_id}.")

    payload = _api_get_json(api_url, session=http_session, measurement=measurement)
    if not isinstance(payload, dict):
        raise RuntimeError(f"Tracker API returned invalid payload for room_id={room_id}.")

    with measurement.phase("tracker_payload_processing"):
        location_counts_by_slot = _extract_collected_location_counts_from_tracker_payload(payload)
        collected_locations = _count_collected_locations(location_counts_by_slot)
        activity_timers_by_slot = _extract_activity_timers_from_tracker_payload(payload)
        hint_pairs = _extract_hint_pairs(payload.get("hints"))
    if not location_counts_by_slot or collected_locations < int(previous_collected_locations or 0):
        raise RuntimeError(f"Tracker API returned missing or decreasing check counts for room_id={room_id}.")
    new_checks = collected_locations > int(previous_collected_locations or 0)
    result: _TrackerRefreshResult = {
        "updated_rows": 0, "new_checks": new_checks, "changed_slots": set(),
        "activity_timers": activity_timers_by_slot, "location_counts": location_counts_by_slot,
    }
    if new_checks:
        with measurement.phase("tracker_slot_lookup"):
            changed_player_slots = _get_changed_player_slots_from_collected_location_counts(
                connection,
                room_id,
                location_counts_by_slot,
            )
        result["changed_slots"] = changed_player_slots or set(location_counts_by_slot)
        if changed_player_slots:
            with measurement.phase("tracker_payload_processing"):
                values = _extract_checked_location_pairs_from_tracker_payload(
                    payload,
                    allowed_player_slot_ids=changed_player_slots,
                )
            if values:
                result["updated_rows"] = _update_tracker_checked_rows(
                    connection, room_id, values, measurement=measurement,
                )

    if hint_pairs:
        with measurement.phase("tracker_hint_sync"):
            result["hint_snapshot"] = _sync_tracker_hints(connection, room_id, api_url, hint_pairs)

    with measurement.phase("tracker_metadata_update"):
        reopened = 0
        if automatic:
            reopened = _reopen_unconfirmed_releases(connection, room_id, list(location_counts_by_slot))
        if new_checks:
            _persist_room_collected_location_counts(connection, room_id, location_counts_by_slot)
        _persist_room_activity_timers(connection, room_id, activity_timers_by_slot)
        if new_checks or reopened:
            _persist_room_collected_locations(connection, room_id, collected_locations)
    if commit:
        # A standalone refresh does not run the worker's scheduling step.
        room_status = None
        if "hint_snapshot" in result or room_id in _hint_cache:
            with connection.cursor() as cur:
                cur.execute("SELECT room_status FROM tracked_rooms WHERE id = %s", (room_id,))
                row = cur.fetchone()
                room_status = row[0] if row else None
        with measurement.phase("tracker_commit"):
            connection.commit()
        _cache_tracker_hints(room_id, result.get("hint_snapshot"), room_status=room_status)
    return result

def _claim_next_location_update_request(connection: psycopg.Connection) -> dict | None:
    # Manual requests are selected separately so automatic deadlines never
    # delay them. Only one refresh worker may consume this queue.
    sources = [(True, "ro.request_update = TRUE", "ro.last_update")]
    if not DEV:
        sources.append((
            False,
            "ro.request_update = FALSE AND ro.next_auto_refresh_at <= NOW()",
            "ro.next_auto_refresh_at",
        ))
    with connection.cursor() as cur:
        for manual, condition, ordering in sources:
            cur.execute(
                f"""
                SELECT ro.room_id, ro.tracker_uid, ro.last_update,
                       ro.collected_locations, tr.tracker_link
                FROM room_options ro
                JOIN tracked_rooms tr ON tr.id = ro.room_id
                WHERE tr.room_status IN ('ready', 'stale') AND {condition}
                ORDER BY {ordering} ASC, ro.room_id ASC
                LIMIT 1
                """
            )
            row = cur.fetchone()
            if row:
                break
    connection.commit()
    if not row:
        return None
    return {
        "room_id": int(row[0]),
        "tracker_uid": str(row[1]),
        "last_update": row[2],
        "collected_locations": int(row[3] or 0),
        "tracker_link": str(row[4] or ""),
        "manual": manual,
    }

def _clear_location_update_request_flag(
    connection: psycopg.Connection,
    room_id: int,
    *,
    manual: bool = True,
    commit: bool = True,
) -> None:
    if int(room_id) < 1:
        return
    with connection.cursor() as cur:
        cur.execute(
            """
            UPDATE room_options
            SET request_update = FALSE
            WHERE room_id = %s AND %s
            """,
            (int(room_id), manual),
        )
    if commit:
        connection.commit()

def _initialize_auto_refresh_schedules(connection: psycopg.Connection) -> None:
    with connection.cursor() as cur:
        cur.execute(
            """
            UPDATE room_options ro
            SET next_auto_refresh_at = clock_timestamp()
            FROM tracked_rooms tr
            WHERE tr.id = ro.room_id
              AND tr.room_status IN ('ready', 'stale')
              AND ro.next_auto_refresh_at IS NULL
            """
        )
    connection.commit()


def _calculate_auto_refresh_schedule(
    now: datetime,
    next_refresh_at: datetime | None,
    no_change_count: int,
    latest_check_at: datetime | None,
    room_status: str,
    *,
    new_checks: bool,
    manual: bool,
    failed: bool = False,
) -> tuple[datetime, int, str]:
    count = min(max(int(no_change_count), 0), AUTO_REFRESH_DAILY_STAGE)
    inactive = (
        latest_check_at is not None
        and now - latest_check_at >= intervals.REFRESH_INACTIVE_THRESHOLD
    )
    if failed:
        interval = (
            intervals.REFRESH_INACTIVE_INTERVAL
            if count == AUTO_REFRESH_DAILY_STAGE
            else intervals.REFRESH_INTERVALS[count]
        )
        retry_at = now + max(intervals.REFRESH_ERROR_RETRY, interval)
        return max(next_refresh_at or retry_at, retry_at), count, room_status
    # A release resets stage zero. Give an unchanged/cached tracker response
    # one short follow-up instead of immediately returning to the daily stage.
    if inactive and (new_checks or count > 0):
        return now + intervals.REFRESH_INACTIVE_INTERVAL, AUTO_REFRESH_DAILY_STAGE, "stale"
    if new_checks:
        return now + intervals.REFRESH_INTERVALS[0], 0, "ready"
    count = min(count, len(intervals.REFRESH_INTERVALS) - 1)
    if not manual:
        count = min(count + 1, len(intervals.REFRESH_INTERVALS) - 1)
    status = "stale" if inactive else "ready"
    interval = intervals.REFRESH_INTERVALS[count]
    return now + interval, count, status


def _record_observed_check_activity(
    connection: psycopg.Connection, room_id: int, changed_slots: set[int],
    activity_timers: dict[int, datetime], location_counts: dict[int, int],
) -> None:
    # Prefer the upstream timestamp over the local observation time.
    known_activity_slots = {
        slot for slot, count in location_counts.items() if slot in activity_timers or count > 0
    }
    values = [(slot, count, activity_timers.get(slot)) for slot, count in sorted(location_counts.items())]
    placeholders = sql.SQL(", ").join([sql.SQL("(%s, %s, %s::timestamptz)")] * len(values))
    params = [value for row in values for value in row]
    with connection.cursor() as cur:
        cur.execute(
            sql.SQL(
                """
                UPDATE room_players AS p
                SET last_tracker_activity_at = CASE
                    WHEN v.activity_time IS NOT NULL THEN v.activity_time
                    WHEN p.last_tracker_activity_at IS NULL OR p.player_slot_id = ANY(%s)
                    THEN clock_timestamp()
                    ELSE p.last_tracker_activity_at
                END
                FROM (VALUES {values}) AS v(player_slot_id, location_count, activity_time)
                WHERE p.room_id = %s AND p.player_slot_id = v.player_slot_id
                  AND (
                      (v.activity_time IS NOT NULL AND p.last_tracker_activity_at IS DISTINCT FROM v.activity_time)
                      OR (v.activity_time IS NULL AND (
                          p.player_slot_id = ANY(%s)
                          OR (p.last_tracker_activity_at IS NULL AND (v.location_count > 0 OR NOT %s))
                      ))
                  )
                """
            ).format(values=placeholders),
            [sorted(changed_slots), *params, room_id, sorted(changed_slots), bool(known_activity_slots)],
        )
        if known_activity_slots:
            # Unplayed slots and ItemLink groups must not make old checks look
            # recent just because a fallback baseline was initialized for them.
            cur.execute(
                """
                UPDATE room_players SET last_tracker_activity_at = NULL
                WHERE room_id = %s AND tracker_collected_locations = 0
                  AND last_tracker_activity_at IS NOT NULL
                  AND NOT (player_slot_id = ANY(%s))
                """,
                (room_id, sorted(known_activity_slots)),
            )


def _finish_location_refresh(
    connection: psycopg.Connection,
    request_row: dict,
    *,
    new_checks: bool = False,
    failed: bool = False,
) -> str | None:
    room_id = int(request_row["room_id"])
    manual = bool(request_row["manual"])
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT ro.next_auto_refresh_at, ro.auto_refresh_no_change_count,
                   activity.latest_tracker_activity_at, tr.room_status, clock_timestamp()
            FROM room_options ro
            JOIN tracked_rooms tr ON tr.id = ro.room_id
            LEFT JOIN room_latest_player_activity activity ON activity.room_id = ro.room_id
            WHERE ro.room_id = %s AND tr.room_status IN ('ready', 'stale')
            FOR UPDATE OF ro, tr
            """,
            (room_id,),
        )
        row = cur.fetchone()
        if not row:
            return
        next_at, count, status = _calculate_auto_refresh_schedule(
            row[4], row[0], row[1], row[2], str(row[3]),
            new_checks=new_checks, manual=manual, failed=failed,
        )
        cur.execute(
            """
            UPDATE room_options
            SET next_auto_refresh_at = %s, auto_refresh_no_change_count = %s,
                last_update = CASE WHEN %s THEN last_update ELSE %s END
            WHERE room_id = %s
            """,
            (next_at, count, failed, row[4], room_id),
        )
        if not failed:
            cur.execute(
                "UPDATE tracked_rooms SET room_status = %s, generation_error = NULL WHERE id = %s",
                (status, room_id),
            )
    _clear_location_update_request_flag(connection, room_id, manual=manual, commit=False)
    return status


def _set_release_timeouts(connection: psycopg.Connection) -> None:
    with connection.cursor() as cur:
        cur.execute("SET LOCAL lock_timeout TO '1s'")
        cur.execute("SET LOCAL statement_timeout TO '5s'")


@contextmanager
def _release_room_lock(connection: psycopg.Connection, room_id: int) -> Iterator[bool]:
    lock_name = f"pasta:release:{int(room_id)}"
    acquired = False
    try:
        with connection.transaction():
            _set_release_timeouts(connection)
            with connection.cursor() as cur:
                cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (lock_name,))
                acquired = bool(cur.fetchone()[0])
        yield acquired
    finally:
        if acquired:
            try:
                with connection.transaction():
                    _set_release_timeouts(connection)
                    with connection.cursor() as cur:
                        cur.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (lock_name,))
            except Exception:
                # Closing the session also releases its advisory locks.
                connection.close()
                raise


def _list_release_candidates(connection: psycopg.Connection) -> list[int]:
    _set_release_timeouts(connection)
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT
                ru.room_id
            FROM room_options ru
            JOIN tracked_rooms tr
                ON tr.id = ru.room_id
            WHERE tr.room_status IN ('ready', 'stale')
              AND NULLIF(BTRIM(ru.release_requested_by_discord_id), '') IS NOT NULL
            ORDER BY ru.last_update ASC
            """
        )
        rows = cur.fetchall()
    connection.commit()
    return [int(row[0]) for row in rows]

def _get_release_request(connection: psycopg.Connection, room_id: int) -> _ReleaseRequest | None:
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT ro.release_requested_by_discord_id, ro.room_port,
                   ro.room_password, tr.tracker_link,
                   (SELECT COUNT(*) FROM room_players p
                    WHERE p.room_id = ro.room_id AND p.is_claimable = TRUE)
            FROM room_options ro
            JOIN tracked_rooms tr ON tr.id = ro.room_id
            WHERE ro.room_id = %s AND tr.room_status IN ('ready', 'stale')
              AND NULLIF(BTRIM(ro.release_requested_by_discord_id), '') IS NOT NULL
            """,
            (int(room_id),),
        )
        row = cur.fetchone()
    if not row:
        return None
    return {"requested_by": str(row[0]).strip(), "room_port": row[1], "player_count": int(row[4]),
            "room_password": str(row[2] or "").strip(), "tracker_link": str(row[3] or "").strip()}

def _finish_release_request(
    connection: psycopg.Connection, room_id: int, *, released: bool = False, changed: bool = False,
) -> int:
    with connection.cursor() as cur:
        # After waiting for an enqueuer, the next statement must see its committed rows.
        cur.execute("SELECT room_id FROM room_options WHERE room_id = %s FOR UPDATE", (int(room_id),))
        if not cur.fetchone():
            return 0
        cur.execute(
            """
            UPDATE room_options
            SET release_requested_by_discord_id = CASE WHEN EXISTS (
                    SELECT 1 FROM room_items
                    WHERE room_id = %s AND request_release = TRUE AND check_status IN ('Open', 'Filler', 'Bugged')
                ) THEN release_requested_by_discord_id ELSE NULL END,
                next_auto_refresh_at = CASE WHEN %s
                    THEN clock_timestamp() + %s ELSE next_auto_refresh_at END,
                auto_refresh_no_change_count = CASE WHEN %s
                    THEN 0 ELSE auto_refresh_no_change_count END,
                view_revision = view_revision + CASE WHEN %s THEN 1 ELSE 0 END
            WHERE room_id = %s
            """,
            (int(room_id), released, intervals.REFRESH_AFTER_RELEASE, released, released or changed, int(room_id)),
        )
        return int(cur.rowcount or 0)

def _get_release_request_admin_tag_name(
    connection: psycopg.Connection,
    discord_id: str,
) -> str:
    discord_id_clean = str(discord_id or "").strip()
    if not discord_id_clean:
        return "admin"
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT COALESCE(NULLIF(BTRIM(global_name), ''), username, discord_id)
            FROM discord_users
            WHERE discord_id = %s
            LIMIT 1
            """,
            (discord_id_clean,),
        )
        row = cur.fetchone()
    username = str((row or [""])[0] or "").strip()
    if username:
        return username
    return f"admin_{discord_id_clean}"

def _get_requested_release_rows(connection: psycopg.Connection, room_id: int) -> list[_ReleaseRow]:
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT
                m.id,
                finder.id AS finder_player_id,
                finder.player_slotname AS finder_name,
                finder.game AS finder_game,
                location_entry.entry_code AS location_code
            FROM room_items m
            JOIN room_players finder
                ON finder.id = m.finder_player_id
            JOIN fact_datapackage_entries location_entry
                ON location_entry.id = m.location_entry_id
            WHERE m.room_id = %s AND m.request_release = TRUE
              AND m.check_status IN ('Open', 'Filler', 'Bugged')
            ORDER BY m.id ASC
            """,
            (int(room_id),),
        )
        rows = cur.fetchall()
    result: list[_ReleaseRow] = []
    for row in rows:
        result.append(
            {
                "id": int(row[0]),
                "finder_player_id": int(row[1]),
                "finder_name": str(row[2] or "").strip(),
                "finder_game": str(row[3] or "").strip(),
                "location_code": int(row[4]),
            }
        )
    return result

def _clear_request_release_flags(connection: psycopg.Connection, room_id: int, row_ids: list[int]) -> int:
    if not row_ids:
        return 0
    with connection.cursor() as cur:
        cur.execute(
            """
            UPDATE room_items
            SET request_release = FALSE,
                check_status = CASE WHEN check_status = 'Checked' THEN 'Checked' ELSE 'Release' END
            WHERE room_id = %s AND id = ANY(%s)
              AND request_release = TRUE
            """,
            (int(room_id), list(row_ids)),
        )
        updated = int(cur.rowcount or 0)
    return updated

def _reset_failed_release_rows(
    connection: psycopg.Connection,
    room_id: int,
    row_ids: list[int],
) -> int:
    if not row_ids:
        return 0
    with connection.cursor() as cur:
        cur.execute(
            """
            UPDATE room_items
            SET request_release = FALSE,
                check_status = CASE WHEN check_status = 'Bugged' THEN 'Bugged' ELSE 'Open' END
            WHERE room_id = %s AND id = ANY(%s)
              AND request_release = TRUE
              AND check_status IN ('Open', 'Filler', 'Bugged')
            """,
            (int(room_id), list(row_ids)),
        )
        updated = int(cur.rowcount or 0)
    return updated


def _validate_release_request(
    request: _ReleaseRequest, release_rows: list[_ReleaseRow], *, connection: psycopg.Connection,
) -> str:
    try:
        port = int(request["room_port"])
        if not 1 <= port <= 65535:
            raise ValueError("port out of range")
        server_url = _build_ap_server_url(request["tracker_link"], port, connection=connection)
    except (TypeError, ValueError, RuntimeError) as exc:
        raise ReleaseRequestError("The room has no valid Archipelago server address and port.") from exc
    if any(not row["finder_name"] or not row["finder_game"] or row["location_code"] <= 0 for row in release_rows):
        raise ReleaseRequestError("The requested checks contain invalid slot, game or location values.")
    return server_url


def _release_room_is_current(connection: psycopg.Connection, room_id: int, tracker_link: str) -> bool:
    with connection.cursor() as cur:
        cur.execute(
            """SELECT id FROM tracked_rooms
               WHERE id = %s AND tracker_link = %s AND room_status IN ('ready', 'stale')
               FOR KEY SHARE NOWAIT""",
            (int(room_id), tracker_link),
        )
        return cur.fetchone() is not None

def _process_release_room(connection: psycopg.Connection, room_id: int) -> int:
    measurement = None
    try:
        with connection.transaction():
            _set_release_timeouts(connection)
            request = _get_release_request(connection, room_id)
            if request is None:
                return 0
            measurement = PERFORMANCE_METRICS.start_job("release", room_id=room_id, trigger_source="backend")
            with measurement.phase("load_release_rows"):
                release_rows = _get_requested_release_rows(connection, room_id)
            if not release_rows:
                with measurement.phase("clear_request_signal"):
                    _finish_release_request(connection, room_id)
            else:
                tag_username = _get_release_request_admin_tag_name(connection, request["requested_by"])

        if not release_rows:
            measurement.finish("cancelled")
            return 0

        successful_ids: list[int] = []
        failed_ids: list[int] = []
        measurement_error: BaseException | None = None
        try:
            with connection.transaction():
                server_url = _validate_release_request(request, release_rows, connection=connection)
        except ReleaseRequestError as exc:
            measurement_error = exc
            failed_ids = [row["id"] for row in release_rows]
            logger.warning("Invalid release request for room_id=%s: %s", room_id, exc)
        else:
            groups: dict[int, list[_ReleaseRow]] = {}
            for row in release_rows:
                groups.setdefault(row["finder_player_id"], []).append(row)
            client = archi_client.ArchipelagoClientSession(
                server_url=server_url, room_password=request["room_password"] or None,
                expected_player_count=request["player_count"],
            )
            for finder_id, rows in groups.items():
                try:
                    with measurement.phase("ap_websocket"):
                        asyncio.run(client.send_location_checks(
                            username=rows[0]["finder_name"],
                            game=rows[0]["finder_game"],
                            location_ids=[row["location_code"] for row in rows],
                            tag_username=tag_username,
                        ))
                    successful_ids.extend(row["id"] for row in rows)
                except archi_client.RoomSizeMismatchError as exc:
                    measurement_error = exc
                    sent = set(successful_ids)
                    failed_ids = [row["id"] for row in release_rows if row["id"] not in sent]
                    logger.warning("Release stopped for room_id=%s: %s", room_id, exc)
                    break
                except Exception as exc:
                    measurement_error = exc
                    failed_ids.extend(row["id"] for row in rows)
                    logger.exception("Release connection failed for room_id=%s finder_player_id=%s.", room_id, finder_id)

        with measurement.phase("persist_release_result"):
            with connection.transaction():
                _set_release_timeouts(connection)
                current = _release_room_is_current(connection, room_id, request["tracker_link"])
                if current:
                    cleared_count = _clear_request_release_flags(connection, room_id, successful_ids)
                    reset_count = _reset_failed_release_rows(connection, room_id, failed_ids)
                    _finish_release_request(
                        connection, room_id, released=bool(successful_ids), changed=bool(cleared_count or reset_count),
                    )
        if not current:
            measurement.finish("cancelled")
            return 0
        logger.info("Released %s requested locations for room_id=%s via AP LocationChecks.", cleared_count, room_id)
        measurement.finish("failed" if measurement_error else "completed", measurement_error)
        return cleared_count
    except Exception as exc:
        if measurement is not None:
            measurement.finish("failed", exc)
        raise


def _process_requested_location_releases(
    connection: psycopg.Connection, *, retry_deadlines: dict[int, float],
) -> int:
    now = time.monotonic()
    for room_id in [room for room, deadline in retry_deadlines.items() if deadline <= now]:
        del retry_deadlines[room_id]
    # Room ID 0 represents a failed queue read, before a room could be selected.
    if 0 in retry_deadlines:
        return 0
    try:
        candidates = _list_release_candidates(connection)
    except Exception:
        connection.rollback()
        retry_deadlines[0] = time.monotonic() + intervals.RELEASE_RETRY_DELAY.total_seconds()
        raise
    processed = 0
    for room_id in candidates:
        if room_id in retry_deadlines:
            continue
        try:
            with _release_room_lock(connection, room_id) as acquired:
                if acquired:
                    processed += _process_release_room(connection, room_id)
        except Exception:
            connection.rollback()
            retry_deadlines[room_id] = time.monotonic() + intervals.RELEASE_RETRY_DELAY.total_seconds()
            logger.exception("Failed while processing requested releases for room_id=%s; retry delayed.", room_id)
    return processed

def _ensure_tracked_rooms_done_table(connection: psycopg.Connection) -> None:
    with connection.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS tracked_rooms_done (
                id BIGINT NOT NULL,
                seed VARCHAR(512) NOT NULL,
                room_status VARCHAR(32) NOT NULL DEFAULT 'done',
                generation_error VARCHAR(512),
                room_name VARCHAR(64),
                tracker_link VARCHAR(512) NOT NULL,
                created_by_discord_id VARCHAR(64) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                done_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                total_checks BIGINT DEFAULT NULL
            )
            """
        )


def _archive_tracked_room_done(
    connection: psycopg.Connection,
    room_id: int,
    final_status: str,
    total_checks: int,
) -> None:
    _ensure_tracked_rooms_done_table(connection)
    with connection.cursor() as cur:
        cur.execute(
            """
            INSERT INTO tracked_rooms_done (
                id,
                seed,
                room_status,
                generation_error,
                room_name,
                tracker_link,
                created_by_discord_id,
                created_at,
                done_at,
                total_checks
            )
            SELECT
                id,
                seed,
                %s,
                NULL,
                room_name,
                tracker_link,
                created_by_discord_id,
                created_at,
                NOW(),
                %s
            FROM tracked_rooms
            WHERE id = %s
            """,
            (final_status, int(total_checks), room_id),
        )
        if cur.rowcount != 1:
            raise RuntimeError(f"tracked_rooms row not found for archive id={room_id}")


def _claim_next_done_room_missing_total_checks(connection: psycopg.Connection) -> dict | None:
    _ensure_tracked_rooms_done_table(connection)
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT ctid::TEXT, id, tracker_link
            FROM tracked_rooms_done
            WHERE total_checks IS NULL
            ORDER BY done_at ASC, id ASC
            LIMIT 1
            FOR UPDATE SKIP LOCKED
            """
        )
        row = cur.fetchone()
        if not row:
            connection.commit()
            return None
        return {
            "row_ctid": str(row[0]),
            "room_id": int(row[1]),
            "tracker_link": str(row[2] or ""),
        }


def _persist_done_room_total_checks(
    connection: psycopg.Connection,
    row_ctid: str,
    total_checks: int,
) -> None:
    with connection.cursor() as cur:
        cur.execute(
            """
            UPDATE tracked_rooms_done
            SET total_checks = %s
            WHERE ctid = %s::tid
            """,
            (int(total_checks), row_ctid),
        )
    connection.commit()


def _cleanup_room_data(
    connection: psycopg.Connection,
    room_id: int,
    final_status: str = "done",
    http_session: requests.Session | None = None,
    *,
    commit: bool = True,
) -> None:
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT tracker_link
            FROM tracked_rooms
            WHERE id = %s
            """,
            (room_id,),
        )
        row = cur.fetchone()
    if not row:
        raise RuntimeError(f"tracked_rooms row not found for cleanup id={room_id}")

    total_checks = _fetch_total_checks_from_tracker_link(
        str(row[0] or ""), http_session=http_session, connection=connection,
    )
    with connection.cursor() as cur:
        _archive_tracked_room_done(connection, room_id, final_status, total_checks)
        cur.execute("DELETE FROM room_items WHERE room_id = %s", (int(room_id),))
        cur.execute(
            """
            DELETE FROM room_followers
            WHERE room_id = %s
            """,
            (room_id,),
        )

        cur.execute(
            """
            DELETE FROM room_options
            WHERE room_id = %s
            """,
            (room_id,),
        )
        cur.execute(
            """
            DELETE FROM room_players
            WHERE room_id = %s
            """,
            (room_id,),
        )
        cur.execute(
            """
            DELETE FROM tracked_rooms
            WHERE id = %s
            """,
            (room_id,),
        )


    if commit:
        connection.commit()
        _hint_cache.pop(room_id, None)

def _finalize_room_if_completed(
    connection: psycopg.Connection,
    room_id: int,
    http_session: requests.Session | None = None,
    *,
    commit: bool = True,
) -> bool:
    with connection.cursor() as cur:
        cur.execute("SELECT room_status FROM tracked_rooms WHERE id = %s FOR UPDATE", (room_id,))
        room = cur.fetchone()
        if not room or room[0] not in ("ready", "stale"):
            if commit:
                connection.commit()
            return False
        cur.execute(
            """
            SELECT EXISTS(
                SELECT 1
                FROM room_items
                WHERE room_id = %s AND check_status IS DISTINCT FROM 'Checked'
                LIMIT 1
            )
            """,
            (int(room_id),),
        )
        has_unchecked = bool((cur.fetchone() or [False])[0])
        if has_unchecked:
            if commit:
                connection.commit()
            return False

    _cleanup_room_data(connection, room_id, final_status="done", http_session=http_session, commit=commit)
    return True

def _process_next_cleanup_room(
    connection: psycopg.Connection,
    http_session: requests.Session | None = None,
    *,
    room_status: str,
    cleanup_retry_deadlines: dict[tuple[str, int], float],
) -> int:
    now = time.monotonic()
    excluded_room_ids = sorted(
        room_id for (status, room_id), deadline in cleanup_retry_deadlines.items()
        if status == room_status and deadline > now
    )
    room_id = _claim_next_cleanup_room(connection, room_status, excluded_room_ids)
    if room_id is None:
        return 0
    retry_key = (room_status, room_id)
    measurement = PERFORMANCE_METRICS.start_job(
        "delete" if room_status == "delete" else "archive",
        room_id=room_id,
        trigger_source="backend",
    )
    try:
        with measurement.phase("cleanup_and_archive"):
            _cleanup_room_data(connection, room_id, final_status=room_status, http_session=http_session)
    except Exception as exc:
        try:
            connection.rollback()
        finally:
            try:
                logger.exception("Failed while cleaning up room_id=%s status=%s.", room_id, room_status)
                measurement.finish("failed", exc)
            finally:
                # Retain the cooldown even if rollback or failure reporting fails.
                cleanup_retry_deadlines[retry_key] = time.monotonic() + intervals.CLEANUP_RETRY_DELAY.total_seconds()
        return 0
    cleanup_retry_deadlines.pop(retry_key, None)
    logger.info("Cleaned up room_id=%s and archived status as %s.", room_id, room_status)
    measurement.finish("completed")
    return 1


def _process_done_room_total_checks_backfill(
    connection: psycopg.Connection,
    http_session: requests.Session | None = None,
    max_rows: int = 5,
) -> int:
    processed = 0
    for _ in range(max(1, int(max_rows))):
        row = _claim_next_done_room_missing_total_checks(connection)
        if not row:
            break
        room_id = int(row["room_id"])
        measurement = PERFORMANCE_METRICS.start_job(
            "backfill",
            room_id=room_id,
            trigger_source="maintenance",
        )
        try:
            with measurement.phase("static_tracker_api"):
                total_checks = _fetch_total_checks_from_tracker_link(
                    str(row.get("tracker_link") or ""),
                    http_session=http_session,
                    connection=connection,
                )
            with measurement.phase("persist_total_checks"):
                _persist_done_room_total_checks(connection, str(row["row_ctid"]), total_checks)
            processed += 1
            logger.info(
                "Backfilled total_checks=%s for archived room_id=%s.",
                total_checks,
                room_id,
            )
            measurement.finish("completed")
        except Exception as exc:
            connection.rollback()
            logger.exception("Failed while backfilling total_checks for archived room_id=%s.", room_id)
            measurement.finish("failed", exc)
    return processed

def _request_room_delete_for_missing_tracker(
    connection: psycopg.Connection,
    room_id: int,
    tracker_link: str,
) -> None:
    with connection.cursor() as cur:
        cur.execute(
            """
            UPDATE tracked_rooms
            SET room_status = 'delete',
                generation_error = NULL
            WHERE id = %s
              AND tracker_link = %s
              AND room_status IN ('ready', 'stale')
            """,
            (room_id, tracker_link),
        )
        delete_requested = cur.rowcount > 0
    connection.commit()
    if delete_requested:
        PERFORMANCE_METRICS.record_job_requested(
            "delete",
            room_id=room_id,
            trigger_source="automatic",
        )


def _process_locations_update(
    connection: psycopg.Connection, http_session: requests.Session | None = None
) -> int:
    request_row = _claim_next_location_update_request(connection)
    if not request_row:
        return 0
    room_id = int(request_row["room_id"])
    tracker_link = str(request_row["tracker_link"] or "")
    measurement = PERFORMANCE_METRICS.start_job(
        "refresh", room_id=room_id,
        trigger_source="manual" if request_row["manual"] else "automatic",
    )
    measurement_status = "completed"
    measurement_error: BaseException | None = None
    room_delete_requested = False
    try:
        with measurement.phase("tracker_api_and_db_update"):
            result = _mark_checked_from_tracker_api(
                connection, room_id, tracker_link,
                tracker_uid=str(request_row["tracker_uid"] or ""),
                previous_collected_locations=int(request_row.get("collected_locations") or 0),
                http_session=http_session, measurement=measurement, commit=False,
                automatic=not request_row["manual"],
            )
        with measurement.phase("completion_check"):
            room_completed = _finalize_room_if_completed(
                connection, room_id, http_session=http_session, commit=False,
            )
        room_status = None
        if not room_completed:
            with measurement.phase("schedule_next_refresh"):
                _record_observed_check_activity(
                    connection, room_id, result["changed_slots"],
                    result["activity_timers"], result["location_counts"],
                )
                room_status = _finish_location_refresh(connection, request_row, new_checks=result["new_checks"])
        with measurement.phase("tracker_commit"):
            connection.commit()
        _cache_tracker_hints(room_id, result.get("hint_snapshot"), room_status=room_status)
        if room_completed:
            logger.info("room_id=%s checks updated. Marked %s and finalized room as done.",
                        room_id, result["updated_rows"])
    except ApiRequestError as exc:
        connection.rollback()
        measurement_status = "failed"
        measurement_error = exc
        if exc.room_deleted:
            try:
                with measurement.phase("request_room_delete"):
                    _request_room_delete_for_missing_tracker(connection, room_id, tracker_link)
                room_delete_requested = True
                measurement_status = "cancelled"
                measurement_error = None
                logger.info("Tracker room no longer exists; queued room_id=%s for deletion.", room_id)
            except Exception as delete_error:
                connection.rollback()
                logger.exception("Failed to queue missing tracker room_id=%s for deletion.", room_id)
                measurement_error = delete_error
        else:
            logger.warning("Tracker refresh failed for room_id=%s. %s %s returned status=%s.",
                           room_id, exc.method, exc.url, exc.status_text)
    except Exception as exc:
        connection.rollback()
        logger.exception("Failed while processing requested location update for room_id=%s.", room_id)
        measurement_status = "failed"
        measurement_error = exc
    finally:
        try:
            if measurement_status == "failed" or room_delete_requested:
                with measurement.phase("clear_request_flag"):
                    if measurement_status == "failed":
                        _finish_location_refresh(connection, request_row, failed=True)
                        connection.commit()
                    else:
                        _clear_location_update_request_flag(
                            connection, room_id, manual=bool(request_row["manual"]),
                        )
        except Exception as exc:
            connection.rollback()
            logger.exception("Failed to finalize refresh state for room_id=%s.", room_id)
            measurement_status = "failed"
            measurement_error = exc
        measurement.finish(measurement_status, measurement_error)
    return 1


def _run_worker_cycle(
    connection: psycopg.Connection,
    http_session: requests.Session,
    *,
    cleanup_retry_deadlines: dict[tuple[str, int], float],
    release_retry_deadlines: dict[int, float],
    run_poll_tasks: bool,
    run_auto_refresh_planning: bool,
    stop: threading.Event | None = None,
) -> int:
    if run_poll_tasks:
        now = time.monotonic()
        expired_keys = [key for key, deadline in cleanup_retry_deadlines.items() if deadline <= now]
        for key in expired_keys:
            del cleanup_retry_deadlines[key]
        for room_status in ("delete", "done"):
            if stop is not None and stop.is_set():
                return 0
            try:
                _process_next_cleanup_room(
                    connection, http_session=http_session, room_status=room_status,
                    cleanup_retry_deadlines=cleanup_retry_deadlines,
                )
            except Exception:
                connection.rollback()
                logger.exception("Failed while processing cleanup queue status=%s.", room_status)

        if stop is not None and stop.is_set():
            return 0
        try:
            _process_requested_location_releases(connection, retry_deadlines=release_retry_deadlines)
        except Exception:
            connection.rollback()
            logger.exception("Failed while processing requested item releases.")

    if stop is not None and stop.is_set():
        return 0
    if run_auto_refresh_planning:
        try:
            _initialize_auto_refresh_schedules(connection)
        except Exception:
            connection.rollback()
            logger.exception("Failed while initializing automatic refresh schedules.")

    processed_refreshes = 0
    try:
        processed_refreshes = _process_locations_update(connection, http_session=http_session)
    except Exception:
        connection.rollback()
        logger.exception("Failed while processing requested location updates.")

    if run_poll_tasks and processed_refreshes < 1 and (stop is None or not stop.is_set()):
        try:
            _process_done_room_total_checks_backfill(connection, http_session=http_session)
        except Exception:
            connection.rollback()
            logger.exception("Failed while backfilling archived room total checks.")

    return int(processed_refreshes or 0)


def _worker_idle_sleep_seconds(
    *,
    now: float,
    poll_interval: float,
    next_poll_tasks_at: float,
    next_auto_refresh_planning_at: float,
    auto_refresh_planning_enabled: bool,
) -> float:
    wait_candidates = [max(intervals.MAIN_MIN_POLL_INTERVAL.total_seconds(), float(poll_interval))]
    wait_candidates.append(max(0.0, float(next_poll_tasks_at) - float(now)))
    if auto_refresh_planning_enabled:
        wait_candidates.append(max(0.0, float(next_auto_refresh_planning_at) - float(now)))
    return min(wait_candidates)


def run_worker_loop(
    stop: threading.Event, poll_interval: float = intervals.MAIN_POLL_INTERVAL.total_seconds(),
) -> None:
    database_url = get_database_url()
    poll_interval_seconds = max(intervals.MAIN_MIN_POLL_INTERVAL.total_seconds(), float(poll_interval))
    logger.info("Backend worker started. Poll interval: %ss", poll_interval_seconds)
    next_poll_tasks_at = 0.0
    next_auto_refresh_planning_at = 0.0
    cleanup_retry_deadlines: dict[tuple[str, int], float] = {}
    release_retry_deadlines: dict[int, float] = {}

    helpers = [_HelperRunner(script, stop) for script in (ROOM_DATA_GENERATOR_SCRIPT, CHEESY_SYNC_SCRIPT)]
    helpers_started = False

    def consume(connection: psycopg.Connection) -> None:
        nonlocal helpers_started, next_poll_tasks_at, next_auto_refresh_planning_at
        _hint_cache.clear()
        if not helpers_started:
            for helper in helpers:
                helper.start()
            helpers_started = True
        while not stop.is_set():
            cycle_started_at = time.monotonic()
            poll_tasks_due = cycle_started_at >= next_poll_tasks_at
            auto_refresh_planning_due = (
                not DEV and cycle_started_at >= next_auto_refresh_planning_at
            )
            processed_refreshes = _run_worker_cycle(
                connection,
                http_session,
                cleanup_retry_deadlines=cleanup_retry_deadlines,
                release_retry_deadlines=release_retry_deadlines,
                run_poll_tasks=poll_tasks_due,
                run_auto_refresh_planning=auto_refresh_planning_due,
                stop=stop,
            )
            cycle_finished_at = time.monotonic()
            if poll_tasks_due:
                next_poll_tasks_at = cycle_started_at + poll_interval_seconds
            if auto_refresh_planning_due:
                next_auto_refresh_planning_at = (
                    cycle_started_at + intervals.REFRESH_PLANNING_INTERVAL.total_seconds()
                )

            if processed_refreshes < 1:
                sleep_seconds = _worker_idle_sleep_seconds(
                    now=cycle_finished_at,
                    poll_interval=poll_interval_seconds,
                    next_poll_tasks_at=next_poll_tasks_at,
                    next_auto_refresh_planning_at=next_auto_refresh_planning_at,
                    auto_refresh_planning_enabled=not DEV,
                )
                if sleep_seconds > 0:
                    stop.wait(sleep_seconds)

    with requests.Session() as http_session:
        try:
            worker_runtime.run_worker(database_url, MAIN_WORKER_LOCK_NAME, stop, consume)
        finally:
            stop.set()
            for helper in helpers:
                helper.join()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="[%(levelname)s] - %(message)s",
    )
    run_worker_loop(worker_runtime.shutdown_event())


if __name__ == "__main__":
    main()


