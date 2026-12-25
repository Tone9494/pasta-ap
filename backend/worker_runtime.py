"""Lifecycle of a queue consumer and its dedicated PostgreSQL session."""

from collections.abc import Callable
import logging
import os
import signal
import sys
import threading
import time

import psycopg

from database.room_tables import require_shared_storage
from shared import sync_intervals as intervals


logger = logging.getLogger("backend.worker_runtime")
DUPLICATE_WORKER_EXIT = 75
CONFIG_ERROR_EXIT = 78


def shutdown_event() -> threading.Event:
    stop = threading.Event()

    def request_stop(signum, frame):
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)

    if "--supervised" in sys.argv:
        # Only the parent holds the write end. EOF also covers a killed parent.
        def watch_parent():
            try:
                os.read(0, 1)
            finally:
                stop.set()

        threading.Thread(target=watch_parent, name="parent-watch", daemon=True).start()
    return stop


def try_worker_lock(connection: psycopg.Connection, name: str) -> bool:
    with connection.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (name,))
        return bool(cur.fetchone()[0])


def run_worker(
    database_url: str,
    lock_name: str,
    stop: threading.Event,
    consume: Callable[[psycopg.Connection], None],
    *,
    autocommit: bool = False,
    wait_for_owner: bool = False,
) -> None:
    """Start a fresh queue loop after each reconnect. Never resume a failed transaction."""
    failures = 0
    previously_owned = False
    while not stop.is_set():
        connection = None
        started = None
        try:
            connection = psycopg.connect(database_url, connect_timeout=5, autocommit=autocommit)
            try:
                require_shared_storage(connection.execute)
            except RuntimeError as exc:
                logger.error("%s cannot start: %s", lock_name, exc)
                raise SystemExit(CONFIG_ERROR_EXIT) from exc
            connection.commit()

            waiting = False
            while not stop.is_set():
                acquired = try_worker_lock(connection, lock_name)
                connection.commit()
                if acquired:
                    break
                if not wait_for_owner and not previously_owned:
                    logger.warning("%s is already running. Exiting without starting helpers.", lock_name)
                    raise SystemExit(DUPLICATE_WORKER_EXIT)
                # The server may still be detecting the old session's disconnect.
                if not waiting:
                    logger.warning("%s is waiting for the previous session to release ownership.", lock_name)
                    waiting = True
                if stop.wait(intervals.WORKER_LOCK_RETRY.total_seconds()):
                    return

            if stop.is_set():
                return
            previously_owned = True
            started = time.monotonic()
            logger.info("%s acquired queue ownership after %d connection failures.", lock_name, failures)
            consume(connection)
            return
        except psycopg.Error as exc:
            state = exc.sqlstate or ""
            if state.startswith("28") or state == "3D000":
                logger.error("%s cannot connect. Check database configuration (SQLSTATE %s).", lock_name, state)
                raise SystemExit(CONFIG_ERROR_EXIT) from exc
            if not (
                (connection is not None and connection.closed)
                or state.startswith("08")
                or state in {"57P01", "57P02", "57P03", "53300"}
                or (not state and isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)))
            ):
                raise
            if started is not None and time.monotonic() - started >= intervals.DATABASE_RECONNECT_RESET.total_seconds():
                failures = 0
            delays = intervals.DATABASE_RECONNECT_DELAYS
            delay = delays[min(failures, len(delays) - 1)].total_seconds()
            failures += 1
            logger.warning(
                "%s database connection failed (%s, SQLSTATE %s). Retry %d in %ds.",
                lock_name, type(exc).__name__, state or "unknown", failures, delay,
            )
        finally:
            if connection is not None:
                connection.close()
        stop.wait(delay)
