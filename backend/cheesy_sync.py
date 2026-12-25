from collections import deque
import logging
from pathlib import Path
import sys
import time

import psycopg
from psycopg import sql
import requests

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend import worker_runtime
from shared import sync_intervals as intervals
from shared.config import get_database_url, load_config, to_bool
from shared.performance_metrics import get_performance_metrics


logger = logging.getLogger("backend.cheesy_sync")
CHEESY_TRACKER_BASE_URL = "https://cheesetrackers.theincrediblewheelofchee.se/api"
CHEESY_WORKER_LOCK_NAME = "pasta:cheesy_sync:worker"
WRITE_MAX_ATTEMPTS = 3


# Use the same eligibility test during planning and immediately before HTTP.
# A failed attempt has its own deadline, including after a manual retry.
_AUTO_DUE = """
    tr.room_status IN ('ready', 'stale')
    AND ro.request_cheesy = FALSE
    AND ro.cheesy_tracker_id ~ '[^[:space:]]'
    AND CASE WHEN ro.cheesy_retry_after IS NOT NULL THEN ro.cheesy_retry_after <= NOW()
             ELSE ro.last_cheesy_sync_at IS NULL OR ro.last_cheesy_sync_at <= NOW() -
                 CASE WHEN tr.room_status = 'ready' THEN %s ELSE %s END
        END
"""


def _plan_automatic_syncs(connection: psycopg.Connection) -> deque[int]:
    # Queue only a minute of IDs in memory. Requested work always takes priority.
    with connection.cursor() as cur:
        cur.execute(
            f"""
            SELECT ro.room_id FROM room_options ro JOIN tracked_rooms tr ON tr.id = ro.room_id
            WHERE {_AUTO_DUE}
            ORDER BY ro.last_cheesy_sync_at ASC NULLS FIRST, ro.room_id
            LIMIT %s
            """,
            (intervals.CHEESY_READY_INTERVAL, intervals.CHEESY_STALE_INTERVAL,
             max(1, intervals.CHEESY_PLANNING_INTERVAL // intervals.CHEESY_AUTO_GAP)),
        )
        return deque(row[0] for row in cur.fetchall())


def _claim_automatic_sync(connection: psycopg.Connection, room_id: int) -> dict | None:
    with connection.cursor() as cur:
        cur.execute(
            f"""
            WITH due AS (
                SELECT ro.room_id, tr.tracker_link
                FROM room_options ro JOIN tracked_rooms tr ON tr.id = ro.room_id
                WHERE ro.room_id = %s AND {_AUTO_DUE}
                FOR UPDATE OF ro SKIP LOCKED
            )
            UPDATE room_options ro SET request_cheesy = TRUE
            FROM due WHERE ro.room_id = due.room_id
            RETURNING ro.cheesy_tracker_id, due.tracker_link
            """,
            (room_id, intervals.CHEESY_READY_INTERVAL, intervals.CHEESY_STALE_INTERVAL),
        )
        row = cur.fetchone()
    if not row:
        return None
    return {"room_id": room_id, "cheesy_tracker_id": row[0].strip(), "tracker_link": row[1]}


def _claim_next_cheesy_request(connection: psycopg.Connection) -> dict | None:
    # The session-wide worker lock owns this queue; no row lock spans HTTP.
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT ro.room_id, ro.cheesy_tracker_id, tr.tracker_link
            FROM room_options ro
            JOIN tracked_rooms tr ON tr.id = ro.room_id
            WHERE ro.request_cheesy = TRUE AND tr.room_status IN ('ready', 'stale')
            ORDER BY ro.last_update ASC, ro.room_id ASC
            LIMIT 1
            """
        )
        row = cur.fetchone()
    if not row:
        return None
    return {"room_id": int(row[0]), "cheesy_tracker_id": str(row[1] or "").strip(),
            "tracker_link": str(row[2] or "").strip()}


def _set_write_timeouts(cur: psycopg.Cursor) -> None:
    cur.execute("SET LOCAL lock_timeout TO '1s'")
    cur.execute("SET LOCAL statement_timeout TO '5s'")


def _clear_cheesy_request_flag(connection: psycopg.Connection, room_id: int, *, failed: bool) -> None:
    with connection.transaction():
        with connection.cursor() as cur:
            _set_write_timeouts(cur)
            cur.execute(
                """UPDATE room_options SET request_cheesy = FALSE,
                       cheesy_retry_after = CASE WHEN %s THEN clock_timestamp() + %s ELSE cheesy_retry_after END
                   WHERE room_id = %s AND request_cheesy = TRUE""",
                (failed, intervals.CHEESY_FAILURE_PAUSE, room_id),
            )


def _request_cheesy_json(method: str, url: str, http_session: requests.Session, *, payload=None):
    response = http_session.request(method, url, json=payload, timeout=(5, 30))
    response.raise_for_status()
    return response.json()


def _create_cheesy_tracker(tracker_link: str, http_session: requests.Session) -> str:
    payload = _request_cheesy_json(
        "POST", f"{CHEESY_TRACKER_BASE_URL}/tracker", http_session, payload={"url": tracker_link},
    )
    tracker_id = str(payload.get("tracker_id") or "").strip() if isinstance(payload, dict) else ""
    if not tracker_id:
        raise RuntimeError("CheesyTracker create response did not include tracker_id.")
    return tracker_id


def _get_cheesy_tracker_payload(cheesy_tracker_id: str, http_session: requests.Session) -> dict:
    payload = _request_cheesy_json(
        "GET", f"{CHEESY_TRACKER_BASE_URL}/tracker/{cheesy_tracker_id}", http_session,
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("games"), list):
        raise RuntimeError("Unexpected CheesyTracker payload.")
    return payload


def _persist_cheesy_tracker_id(connection: psycopg.Connection, room_id: int, tracker_id: str) -> None:
    # Keep a created tracker even if its subsequent HTTP read fails.
    with connection.transaction():
        with connection.cursor() as cur:
            _set_write_timeouts(cur)
            cur.execute(
                "UPDATE room_options SET cheesy_tracker_id = %s WHERE room_id = %s",
                (tracker_id, room_id),
            )


def _extract_cheesy_claim_updates(
    cheesy_payload: dict[str, object],
) -> tuple[list[tuple[int, str]], list[tuple[str, str]], dict[str, int]]:
    raw_games = cheesy_payload.get("games") or []
    if not isinstance(raw_games, list):
        return [], [], {"seen": 0, "skipped": 0, "missing_discord_ids": 0}

    updates: list[tuple[int, str]] = []
    usernames_by_discord_id: dict[str, str] = {}
    stats = {"seen": 0, "skipped": 0, "missing_discord_ids": 0}
    for entry in raw_games:
        if not isinstance(entry, dict):
            stats["skipped"] += 1
            continue
        stats["seen"] += 1
        if str(entry.get("availability_status") or "").strip().casefold() != "claimed":
            stats["skipped"] += 1
            continue

        raw_position = entry.get("position")
        if raw_position is None:
            stats["skipped"] += 1
            continue
        try:
            player_slot_id = int(raw_position)
        except (TypeError, ValueError):
            stats["skipped"] += 1
            continue
        if player_slot_id < 1:
            stats["skipped"] += 1
            continue

        discord_id = str(entry.get("effective_discord_user_id") or "").strip()
        if not discord_id or not discord_id.isdigit() or len(discord_id) > 64:
            stats["missing_discord_ids"] += 1
            stats["skipped"] += 1
            continue

        effective_discord_username = str(entry.get("effective_discord_username") or "").strip()
        if not effective_discord_username or len(effective_discord_username) > 255:
            stats["skipped"] += 1
            continue

        updates.append((player_slot_id, discord_id))
        usernames_by_discord_id.setdefault(discord_id, effective_discord_username)

    users = sorted(usernames_by_discord_id.items())
    return updates, users, stats


def _ensure_cheesy_discord_users(
    connection: psycopg.Connection,
    users: list[tuple[str, str]],
) -> int:
    if not users:
        return 0

    with connection.cursor() as cur:
        placeholders = sql.SQL(", ").join([sql.SQL("(%s, %s)")] * len(users))
        params: list[object] = []
        for discord_id, username in users:
            params.extend([discord_id, username])
        cur.execute(
            sql.SQL(
                """
                INSERT INTO discord_users (discord_id, username, can_create_room)
                SELECT v.discord_id, v.username, TRUE
                FROM (VALUES {values}) AS v(discord_id, username)
                ON CONFLICT (discord_id) DO NOTHING
                """
            ).format(values=placeholders),
            params,
        )
        inserted_count = int(cur.rowcount or 0)
    return inserted_count


def _apply_cheesy_claim_updates(
    connection: psycopg.Connection,
    room_id: int,
    claim_updates: list[tuple[int, str]],
) -> int:
    if not claim_updates:
        return 0

    updates_by_slot: dict[int, str] = {}
    for slot_id, discord_id in claim_updates:
        updates_by_slot[int(slot_id)] = str(discord_id)
    deduped_updates = sorted(updates_by_slot.items())
    with connection.cursor() as cur:
        placeholders = sql.SQL(", ").join([sql.SQL("(%s, %s)")] * len(deduped_updates))
        params: list[object] = []
        for player_slot_id, discord_id in deduped_updates:
            params.extend([player_slot_id, discord_id])
        cur.execute(
            sql.SQL(
                """
                UPDATE room_players AS p
                SET claimed_by_discord_id = v.discord_id
                FROM (VALUES {values}) AS v(player_slot_id, discord_id)
                WHERE p.room_id = %s
                  AND p.player_slot_id = v.player_slot_id
                  AND p.is_claimable = TRUE
                  AND p.claimed_by_discord_id IS DISTINCT FROM v.discord_id
                """
            ).format(values=placeholders),
            [*params, int(room_id)],
        )
        updated_count = int(cur.rowcount or 0)
        cur.execute(
            sql.SQL(
                """
                INSERT INTO room_followers (room_id, discord_user, is_admin)
                SELECT DISTINCT %s, v.discord_id, FALSE
                FROM (VALUES {values}) AS v(player_slot_id, discord_id)
                JOIN room_players AS p
                  ON p.room_id = %s
                 AND p.player_slot_id = v.player_slot_id
                 AND p.claimed_by_discord_id = v.discord_id
                 AND p.is_claimable = TRUE
                JOIN room_options AS ro ON ro.room_id = p.room_id
                WHERE ro.is_private = FALSE AND ro.is_link_only = FALSE
                ON CONFLICT (room_id, discord_user) DO NOTHING
                """
            ).format(values=placeholders),
            [int(room_id), *params, int(room_id)],
        )
        if updated_count:
            cur.execute(
                "UPDATE room_options SET view_revision = view_revision + 1 WHERE room_id = %s",
                (int(room_id),),
            )
    return updated_count


def _write_cheesy_claims(
    connection: psycopg.Connection, room_id: int, tracker_link: str,
    claim_updates: list[tuple[int, str]], users: list[tuple[str, str]],
) -> tuple[int, int] | None:
    for attempt in range(WRITE_MAX_ATTEMPTS):
        try:
            with connection.transaction():
                with connection.cursor() as cur:
                    _set_write_timeouts(cur)
                    # Match the refresh path's players-before-room write order.
                    # NOWAIT also avoids cycles with cleanup or release locks.
                    cur.execute(
                        """
                        SELECT id FROM room_players
                        WHERE room_id = %s AND player_slot_id = ANY(%s) AND is_claimable = TRUE
                        ORDER BY id FOR NO KEY UPDATE NOWAIT
                        """,
                        (room_id, sorted({slot for slot, _discord_id in claim_updates})),
                    )
                    cur.fetchall()
                    cur.execute(
                        """
                        SELECT id FROM tracked_rooms
                        WHERE id = %s AND tracker_link = %s AND room_status IN ('ready', 'stale')
                        FOR KEY SHARE NOWAIT
                        """,
                        (room_id, tracker_link),
                    )
                    if not cur.fetchone():
                        return None
                    cur.execute(
                        """
                        SELECT room_id FROM room_options
                        WHERE room_id = %s AND request_cheesy = TRUE
                        FOR NO KEY UPDATE NOWAIT
                        """,
                        (room_id,),
                    )
                    if not cur.fetchone():
                        return None
                created_users = _ensure_cheesy_discord_users(connection, users)
                updated_count = _apply_cheesy_claim_updates(connection, room_id, claim_updates)
                with connection.cursor() as cur:
                    cur.execute(
                        """UPDATE room_options SET request_cheesy = FALSE,
                               last_cheesy_sync_at = clock_timestamp(), cheesy_retry_after = NULL
                           WHERE room_id = %s""", (room_id,),
                    )
            return created_users, updated_count
        except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable):
            if attempt + 1 >= WRITE_MAX_ATTEMPTS:
                raise
            # Retry the cached payload, never repeat HTTP inside a transaction.
            time.sleep(intervals.CHEESY_WRITE_RETRY_BASE.total_seconds() * (2 ** attempt))
    return None


def _sync_cheesy_claims_for_room(
    connection: psycopg.Connection, room_id: int, tracker_link: str,
    cheesy_tracker_id: str, http_session: requests.Session,
) -> dict[str, int | str] | None:
    tracker_id = str(cheesy_tracker_id or "").strip()
    if not tracker_id:
        tracker_id = _create_cheesy_tracker(tracker_link, http_session)
        _persist_cheesy_tracker_id(connection, room_id, tracker_id)
    payload = _get_cheesy_tracker_payload(tracker_id, http_session)
    claim_updates, users, stats = _extract_cheesy_claim_updates(payload)
    result = _write_cheesy_claims(connection, room_id, tracker_link, claim_updates, users)
    if result is None:
        return None
    created_users, updated_count = result
    return {"cheesy_tracker_id": tracker_id, **stats, "created_users": created_users, "updated": updated_count}


def _process_cheesy_claim_updates(connection: psycopg.Connection, http_session: requests.Session, metrics) -> int:
    request_row = _claim_next_cheesy_request(connection)
    if not request_row:
        return 0
    return _process_request(connection, http_session, metrics, request_row, "backend")


def _process_request(connection, http_session, metrics, request_row: dict, source: str) -> int:
    room_id = request_row["room_id"]
    measurement = metrics.start_job("cheesy_sync", room_id=room_id, trigger_source=source)
    status = "completed"
    error = None
    completed = False
    cleanup_error = None
    try:
        if not request_row["tracker_link"]:
            status = "cancelled"
        else:
            with measurement.phase("cheesy_api_and_db_update"):
                stats = _sync_cheesy_claims_for_room(connection, http_session=http_session, **request_row)
            if stats is None:
                status = "cancelled"
            else:
                completed = True
                logger.info("Cheesy claim sync finished for room_id=%s updated=%s created_users=%s.",
                            room_id, stats["updated"], stats["created_users"])
    except Exception as exc:
        logger.exception("Cheesy claim sync failed for room_id=%s.", room_id)
        status, error = "failed", exc
    finally:
        if not completed:
            try:
                with measurement.phase("clear_request_flag"):
                    _clear_cheesy_request_flag(connection, room_id, failed=status == "failed")
            except Exception as exc:
                logger.exception("Could not clear Cheesy request for room_id=%s.", room_id)
                status, error = "failed", exc
                cleanup_error = exc
        measurement.finish(status, error)
    if isinstance(cleanup_error, psycopg.Error):
        raise cleanup_error
    return 1


def run_cheesy_loop(poll_interval: float = intervals.CHEESY_POLL_INTERVAL.total_seconds()) -> None:
    database_url = get_database_url(for_psycopg=True, project_root=PROJECT_ROOT)
    automatic = not to_bool(load_config({"DEV": "false"}, PROJECT_ROOT)["DEV"])
    metrics = get_performance_metrics()
    stop = worker_runtime.shutdown_event()

    def consume(connection: psycopg.Connection) -> None:
        planned: deque[int] = deque()
        next_plan = next_send = 0.0
        while not stop.is_set():
            if _process_cheesy_claim_updates(connection, http_session, metrics) or stop.is_set():
                continue
            now = time.monotonic()
            if automatic and now >= next_plan:
                planned = _plan_automatic_syncs(connection)
                next_plan = now + intervals.CHEESY_PLANNING_INTERVAL.total_seconds()
            if planned and now >= next_send:
                row = _claim_automatic_sync(connection, planned.popleft())
                if row:
                    _process_request(connection, http_session, metrics, row, "automatic")
                    next_send = time.monotonic() + intervals.CHEESY_AUTO_GAP.total_seconds()
                continue
            delay = min(poll_interval, next_send - now) if planned else poll_interval
            stop.wait(delay)

    with requests.Session() as http_session:
        # Autocommit keeps queue reads and HTTP outside transactions.
        worker_runtime.run_worker(
            database_url, CHEESY_WORKER_LOCK_NAME, stop, consume, autocommit=True, wait_for_owner=True,
        )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] - %(message)s")
    try:
        run_cheesy_loop()
    finally:
        get_performance_metrics().close()


if __name__ == "__main__":
    main()
