import atexit
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
import logging
import os
from queue import Empty, Full, Queue
import random
import socket
import threading
import time
import uuid
from typing import Iterator

import psycopg
from psycopg.types.json import Jsonb

from shared.config import PROJECT_ROOT, get_database_url, load_config, to_bool


logger = logging.getLogger("shared.performance_metrics")
_QUEUE_MAX_SIZE = 5_000
_BATCH_MAX_SIZE = 100
_WARNING_INTERVAL_SECONDS = 60.0
_AUTOMATIC_REFRESH_MIN_EXECUTION_MS = 5_000
_REQUEST_PHASE_NAMES = frozenset(
    {
        "calculate_auto_sphere",
        "load_claims",
        "load_filter_options",
        "load_room_context",
        "load_room_metadata",
        "load_rows",
        "load_sphere_slot_counts",
        "load_sphere_summary",
        "render_template",
    }
)
_REQUEST_WORKLOAD_NAMES = frozenset(
    {
        "claimed_slot_count",
        "filter_option_count",
        "rendered_chars",
        "result_row_count",
        "sphere_count",
        "total_checks",
    }
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _duration_ms(start_ns: int, finish_ns: int | None = None) -> int:
    end_ns = time.perf_counter_ns() if finish_ns is None else int(finish_ns)
    return max(0, (end_ns - int(start_ns)) // 1_000_000)


def _parse_sample_rate(raw_value: str) -> float:
    try:
        value = float(str(raw_value or "").strip())
    except (TypeError, ValueError):
        return 0.1
    return min(1.0, max(0.0, value))


def _parse_positive_int(raw_value: str, default: int) -> int:
    try:
        value = int(str(raw_value or "").strip())
    except (TypeError, ValueError):
        return default
    return max(1, value)


def _clean_label(raw_value: object, max_length: int, default: str) -> str:
    value = str(raw_value or "").strip()
    return (value or default)[:max_length]


def _worker_id() -> str:
    return _clean_label(
        f"{socket.gethostname()}:{os.getpid()}:{threading.current_thread().name}",
        128,
        "unknown",
    )


@dataclass
class RequestMeasurement:
    started_at: datetime
    started_ns: int
    sampled: bool
    room_id: int | None = None
    phase_timings: dict[str, int] = field(default_factory=dict)
    workload_metrics: dict[str, int] = field(default_factory=dict)
    db_query_count: int = 0
    db_time_ns: int = 0
    db_max_query_ns: int = 0

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        phase_name = str(name or "").strip()
        if phase_name not in _REQUEST_PHASE_NAMES:
            yield
            return
        phase_start_ns = time.perf_counter_ns()
        try:
            yield
        finally:
            elapsed_ms = _duration_ms(phase_start_ns)
            self.phase_timings[phase_name] = self.phase_timings.get(phase_name, 0) + elapsed_ms

    def set_room_id(self, room_id: int | None) -> None:
        try:
            room_id_value = int(room_id) if room_id is not None else 0
        except (TypeError, ValueError):
            return
        if room_id_value > 0:
            self.room_id = room_id_value

    def set_workload_metric(self, name: str, value: int | None) -> None:
        metric_name = str(name or "").strip()
        if metric_name not in _REQUEST_WORKLOAD_NAMES or value is None:
            return
        try:
            metric_value = int(value)
        except (TypeError, ValueError):
            return
        if metric_value >= 0:
            self.workload_metrics[metric_name] = metric_value

    def record_database_query(self, duration_ns: int) -> None:
        try:
            duration_ns_value = max(0, int(duration_ns))
        except (TypeError, ValueError):
            return
        self.db_query_count += 1
        self.db_time_ns += duration_ns_value
        self.db_max_query_ns = max(self.db_max_query_ns, duration_ns_value)

    @property
    def db_time_ms(self) -> int:
        return max(0, self.db_time_ns // 1_000_000)

    @property
    def db_max_query_ms(self) -> int:
        return max(0, self.db_max_query_ns // 1_000_000)


class JobMeasurement:
    def __init__(
        self,
        client: "PerformanceMetricsClient",
        job_type: str,
        *,
        room_id: int | None,
        trigger_source: str,
    ) -> None:
        self._client = client
        self.job_type = _clean_label(job_type, 32, "unknown")
        self.room_id = int(room_id) if room_id is not None else None
        self.trigger_source = _clean_label(trigger_source, 32, "backend")
        self.run_token = uuid.uuid4()
        self.started_at = _utcnow()
        self.started_ns = time.perf_counter_ns()
        self.phase_timings: dict[str, int] = {}
        self._finished = False
        # Automatic refreshes are persisted only after their outcome is known.
        self._defer_until_finish = self.job_type == "refresh" and self.trigger_source == "automatic"
        if client.enabled and not self._defer_until_finish:
            client._enqueue(
                {
                    "kind": "job_start",
                    "room_id": self.room_id,
                    "job_type": self.job_type,
                    "trigger_source": self.trigger_source,
                    "run_token": self.run_token,
                    "started_at": self.started_at,
                    "worker_id": _worker_id(),
                }
            )

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        phase_name = _clean_label(name, 64, "other")
        phase_start_ns = time.perf_counter_ns()
        try:
            yield
        finally:
            elapsed_ms = _duration_ms(phase_start_ns)
            self.phase_timings[phase_name] = self.phase_timings.get(phase_name, 0) + elapsed_ms

    def finish(self, status: str = "completed", error: BaseException | None = None) -> None:
        if self._finished:
            return
        self._finished = True
        status_clean = status if status in {"completed", "failed", "cancelled"} else "failed"
        error_type = error.__class__.__name__[:128] if error is not None else None
        finished_at = _utcnow()
        execution_ms = _duration_ms(self.started_ns)
        if (
            self._defer_until_finish
            and status_clean == "completed"
            and execution_ms <= _AUTOMATIC_REFRESH_MIN_EXECUTION_MS
        ):
            return
        if self._client.enabled:
            self._client._enqueue(
                {
                    "kind": "job_finish",
                    "room_id": self.room_id,
                    "job_type": self.job_type,
                    "trigger_source": self.trigger_source,
                    "run_token": self.run_token,
                    "started_at": self.started_at,
                    "finished_at": finished_at,
                    "execution_ms": execution_ms,
                    "status": status_clean,
                    "phase_timings": dict(self.phase_timings),
                    "error_type": error_type,
                    "worker_id": _worker_id(),
                }
            )


class PerformanceMetricsClient:
    def __init__(self) -> None:
        config = load_config(
            {
                "PERFORMANCE_METRICS_ENABLED": "true",
                "PERFORMANCE_REQUEST_SAMPLE_RATE": "0.10",
                "PERFORMANCE_SLOW_REQUEST_MS": "750",
            },
            PROJECT_ROOT,
        )
        self.enabled = to_bool(config["PERFORMANCE_METRICS_ENABLED"])
        self.request_sample_rate = _parse_sample_rate(config["PERFORMANCE_REQUEST_SAMPLE_RATE"])
        self.slow_request_ms = _parse_positive_int(config["PERFORMANCE_SLOW_REQUEST_MS"], 750)
        self._events: Queue[dict | None] = Queue(maxsize=_QUEUE_MAX_SIZE)
        self._thread: threading.Thread | None = None
        self._thread_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._last_warning_at = 0.0
        self._dropped_events = 0
        self._database_url = ""
        if self.enabled:
            try:
                self._database_url = get_database_url(for_psycopg=True, project_root=PROJECT_ROOT)
            except Exception:
                self.enabled = False
                logger.warning("Performance metrics disabled because DATABASE_URL is unavailable.", exc_info=True)

    def start_job(
        self,
        job_type: str,
        *,
        room_id: int | None = None,
        trigger_source: str = "backend",
    ) -> JobMeasurement:
        return JobMeasurement(
            self,
            job_type,
            room_id=room_id,
            trigger_source=trigger_source,
        )

    def record_job_requested(
        self,
        job_type: str,
        *,
        room_id: int,
        trigger_source: str,
        requested_at: datetime | None = None,
    ) -> None:
        if not self.enabled:
            return
        self._enqueue(
            {
                "kind": "job_request",
                "room_id": int(room_id),
                "job_type": _clean_label(job_type, 32, "unknown"),
                "trigger_source": _clean_label(trigger_source, 32, "backend"),
                "requested_at": requested_at or _utcnow(),
            }
        )

    def start_request(self) -> RequestMeasurement | None:
        if not self.enabled:
            return None
        return RequestMeasurement(
            started_at=_utcnow(),
            started_ns=time.perf_counter_ns(),
            sampled=random.random() < self.request_sample_rate,
        )

    def finish_request(
        self,
        measurement: RequestMeasurement | None,
        *,
        endpoint: str,
        method: str,
        status_code: int,
    ) -> None:
        if not self.enabled or measurement is None:
            return
        duration_ms = _duration_ms(measurement.started_ns)
        is_slow = duration_ms >= self.slow_request_ms
        is_error = int(status_code) >= 500
        if not measurement.sampled and not is_slow and not is_error:
            return
        self._enqueue(
            {
                "kind": "request",
                "request_started_at": measurement.started_at,
                "endpoint": _clean_label(endpoint, 128, "unmatched"),
                "method": _clean_label(method.upper(), 8, "GET"),
                "status_code": min(599, max(100, int(status_code))),
                "duration_ms": duration_ms,
                "is_slow": is_slow,
                "is_sampled": measurement.sampled,
                "room_id": measurement.room_id,
                "phase_timings": dict(measurement.phase_timings),
                "db_query_count": measurement.db_query_count,
                "db_time_ms": measurement.db_time_ms,
                "db_max_query_ms": measurement.db_max_query_ms,
                "workload_metrics": dict(measurement.workload_metrics),
                "worker_id": _worker_id(),
            }
        )

    def close(self) -> None:
        if not self.enabled:
            return
        self._stop_event.set()
        try:
            self._events.put_nowait(None)
        except Full:
            pass
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=2.0)

    def _enqueue(self, event: dict) -> None:
        if not self.enabled or self._stop_event.is_set():
            return
        try:
            self._ensure_thread()
        except Exception:
            self._dropped_events += 1
            self._warn_rate_limited(
                "Could not start performance metrics writer; dropped events=%s.",
                self._dropped_events,
                exc_info=True,
            )
            return
        try:
            self._events.put_nowait(event)
        except Full:
            self._dropped_events += 1
            self._warn_rate_limited(
                "Performance metrics queue is full; dropped events=%s.",
                self._dropped_events,
            )

    def _ensure_thread(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        with self._thread_lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._thread_main,
                name="performance-metrics-writer",
                daemon=True,
            )
            self._thread.start()

    def _thread_main(self) -> None:
        connection: psycopg.Connection | None = None
        while not self._stop_event.is_set() or not self._events.empty():
            try:
                first_event = self._events.get(timeout=0.5)
            except Empty:
                continue
            if first_event is None:
                continue

            batch = [first_event]
            while len(batch) < _BATCH_MAX_SIZE:
                try:
                    next_event = self._events.get_nowait()
                except Empty:
                    break
                if next_event is not None:
                    batch.append(next_event)

            try:
                if connection is None or connection.closed:
                    connection = psycopg.connect(self._database_url, connect_timeout=2)
                    with connection.cursor() as cur:
                        cur.execute("SET lock_timeout TO '250ms'")
                        cur.execute("SET statement_timeout TO '1000ms'")
                    connection.commit()
                with connection.cursor() as cur:
                    self._write_batch(cur, batch)
                connection.commit()
            except Exception:
                self._dropped_events += len(batch)
                self._warn_rate_limited(
                    "Could not persist performance metrics; dropped events=%s.",
                    self._dropped_events,
                    exc_info=True,
                )
                if connection is not None:
                    try:
                        connection.close()
                    except Exception:
                        pass
                connection = None

        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def _write_batch(self, cur: psycopg.Cursor, batch: list[dict]) -> None:
        """Lock all job correlations before writing events in the caller's transaction."""
        correlation_keys = sorted(
            {
                self._job_correlation_key(event)
                for event in batch
                if event.get("kind") in {
                    "job_request",
                    "job_start",
                    "job_finish",
                }
            }
        )
        for correlation_key in correlation_keys:
            cur.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (correlation_key,),
            )
        for event in batch:
            self._write_event(cur, event)

    def _write_event(self, cur: psycopg.Cursor, event: dict) -> None:
        """Dispatch an event with job-correlation locks already held by _write_batch."""
        kind = event.get("kind")
        if kind == "job_start":
            self._write_job_start(cur, event)
        elif kind == "job_finish":
            self._write_job_finish(cur, event)
        elif kind == "job_request":
            self._write_job_request(cur, event)
        elif kind == "request":
            self._write_request(cur, event)

    @staticmethod
    def _job_correlation_key(event: dict) -> str:
        return f"performance_jobs:{event.get('room_id')}:{event['job_type']}"

    @staticmethod
    def _write_job_request(cur: psycopg.Cursor, event: dict) -> None:
        """Write a job event after _write_batch acquires its correlation lock."""
        cur.execute(
            """
            WITH candidate AS (
                SELECT id
                FROM performance_jobs
                WHERE room_id IS NOT DISTINCT FROM %s
                  AND job_type = %s
                  AND status IN ('running', 'completed', 'failed', 'cancelled')
                  AND started_at >= %s
                ORDER BY started_at ASC, id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE performance_jobs AS job
            SET requested_at = LEAST(job.requested_at, %s),
                last_requested_at = GREATEST(job.last_requested_at, %s),
                request_count = job.request_count + 1,
                trigger_source = %s,
                queue_wait_ms = GREATEST(
                    0,
                    ROUND(
                        EXTRACT(EPOCH FROM (job.started_at - LEAST(job.requested_at, %s))) * 1000
                    )::BIGINT
                ),
                total_ms = CASE
                    WHEN job.finished_at IS NULL THEN job.total_ms
                    ELSE GREATEST(
                        0,
                        ROUND(
                            EXTRACT(EPOCH FROM (job.finished_at - LEAST(job.requested_at, %s))) * 1000
                        )::BIGINT
                    )
                END
            FROM candidate
            WHERE job.id = candidate.id
            RETURNING job.id
            """,
            (
                event["room_id"],
                event["job_type"],
                event["requested_at"],
                event["requested_at"],
                event["requested_at"],
                event["trigger_source"],
                event["requested_at"],
                event["requested_at"],
            ),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """
            INSERT INTO performance_jobs (
                room_id, job_type, trigger_source, status,
                requested_at, last_requested_at, request_count
            )
            VALUES (%s, %s, %s, 'queued', %s, %s, 1)
            ON CONFLICT (room_id, job_type)
                WHERE room_id IS NOT NULL AND status = 'queued'
            DO UPDATE
            SET requested_at = LEAST(performance_jobs.requested_at, EXCLUDED.requested_at),
                last_requested_at = GREATEST(performance_jobs.last_requested_at, EXCLUDED.last_requested_at),
                request_count = performance_jobs.request_count + 1,
                trigger_source = EXCLUDED.trigger_source
            """,
            (
                event["room_id"],
                event["job_type"],
                event["trigger_source"],
                event["requested_at"],
                event["requested_at"],
            ),
        )

    @staticmethod
    def _write_job_start(cur: psycopg.Cursor, event: dict) -> None:
        """Write a job event after _write_batch acquires its correlation lock."""
        cur.execute(
            """
            SELECT id
            FROM performance_jobs
            WHERE run_token = %s
            LIMIT 1
            """,
            (event["run_token"],),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """
            WITH candidate AS (
                SELECT id
                FROM performance_jobs
                WHERE room_id IS NOT DISTINCT FROM %s
                  AND job_type = %s
                  AND status = 'queued'
                  AND requested_at <= %s
                ORDER BY requested_at ASC, id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE performance_jobs AS job
            SET status = 'running',
                started_at = %s,
                queue_wait_ms = GREATEST(
                    0,
                    ROUND(EXTRACT(EPOCH FROM (%s - job.requested_at)) * 1000)::BIGINT
                ),
                worker_id = %s,
                run_token = %s,
                attempt_count = job.attempt_count + 1
            FROM candidate
            WHERE job.id = candidate.id
            RETURNING job.id
            """,
            (
                event["room_id"],
                event["job_type"],
                event["started_at"],
                event["started_at"],
                event["started_at"],
                event["worker_id"],
                event["run_token"],
            ),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """
            INSERT INTO performance_jobs (
                room_id, job_type, trigger_source, status,
                requested_at, last_requested_at, started_at,
                queue_wait_ms, total_ms, worker_id, run_token,
                attempt_count, request_count
            )
            VALUES (%s, %s, %s, 'running', %s, %s, %s, NULL, NULL, %s, %s, 1, 0)
            ON CONFLICT DO NOTHING
            """,
            (
                event["room_id"],
                event["job_type"],
                event["trigger_source"],
                event["started_at"],
                event["started_at"],
                event["started_at"],
                event["worker_id"],
                event["run_token"],
            ),
        )

    @staticmethod
    def _write_job_finish(cur: psycopg.Cursor, event: dict) -> None:
        """Write a job event after _write_batch acquires its correlation lock."""
        cur.execute(
            """
            UPDATE performance_jobs
            SET status = %s,
                finished_at = %s,
                execution_ms = %s,
                total_ms = CASE
                    WHEN request_count = 0 THEN NULL
                    ELSE GREATEST(
                        0,
                        ROUND(EXTRACT(EPOCH FROM (%s - requested_at)) * 1000)::BIGINT
                    )
                END,
                phase_timings = %s,
                error_type = %s,
                worker_id = COALESCE(worker_id, %s)
            WHERE run_token = %s
              AND status = 'running'
            RETURNING id
            """,
            (
                event["status"],
                event["finished_at"],
                event["execution_ms"],
                event["finished_at"],
                Jsonb(event["phase_timings"]),
                event["error_type"],
                event["worker_id"],
                event["run_token"],
            ),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """
            SELECT id
            FROM performance_jobs
            WHERE run_token = %s
            LIMIT 1
            """,
            (event["run_token"],),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """
            WITH candidate AS (
                SELECT id
                FROM performance_jobs
                WHERE room_id IS NOT DISTINCT FROM %s
                  AND job_type = %s
                  AND status = 'queued'
                  AND requested_at <= %s
                ORDER BY requested_at ASC, id ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE performance_jobs AS job
            SET status = %s,
                started_at = %s,
                finished_at = %s,
                queue_wait_ms = GREATEST(
                    0,
                    ROUND(EXTRACT(EPOCH FROM (%s - job.requested_at)) * 1000)::BIGINT
                ),
                execution_ms = %s,
                total_ms = GREATEST(
                    0,
                    ROUND(EXTRACT(EPOCH FROM (%s - job.requested_at)) * 1000)::BIGINT
                ),
                worker_id = %s,
                run_token = %s,
                attempt_count = job.attempt_count + 1,
                phase_timings = %s,
                error_type = %s
            FROM candidate
            WHERE job.id = candidate.id
            RETURNING job.id
            """,
            (
                event["room_id"],
                event["job_type"],
                event["started_at"],
                event["status"],
                event["started_at"],
                event["finished_at"],
                event["started_at"],
                event["execution_ms"],
                event["finished_at"],
                event["worker_id"],
                event["run_token"],
                Jsonb(event["phase_timings"]),
                event["error_type"],
            ),
        )
        if cur.fetchone() is not None:
            return
        cur.execute(
            """
            INSERT INTO performance_jobs (
                room_id, job_type, trigger_source, status,
                requested_at, last_requested_at, started_at, finished_at,
                queue_wait_ms, execution_ms, total_ms,
                worker_id, run_token, attempt_count, phase_timings, error_type,
                request_count
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NULL, %s, NULL, %s, %s, 1, %s, %s, 0)
            ON CONFLICT (run_token) WHERE run_token IS NOT NULL
            DO UPDATE
            SET status = EXCLUDED.status,
                finished_at = EXCLUDED.finished_at,
                execution_ms = EXCLUDED.execution_ms,
                total_ms = CASE
                    WHEN performance_jobs.request_count = 0 THEN NULL
                    ELSE GREATEST(
                        0,
                        ROUND(
                            EXTRACT(
                                EPOCH FROM (
                                    EXCLUDED.finished_at - performance_jobs.requested_at
                                )
                            ) * 1000
                        )::BIGINT
                    )
                END,
                phase_timings = EXCLUDED.phase_timings,
                error_type = EXCLUDED.error_type,
                worker_id = COALESCE(performance_jobs.worker_id, EXCLUDED.worker_id)
            WHERE performance_jobs.status = 'running'
            """,
            (
                event["room_id"],
                event["job_type"],
                event["trigger_source"],
                event["status"],
                event["started_at"],
                event["started_at"],
                event["started_at"],
                event["finished_at"],
                event["execution_ms"],
                event["worker_id"],
                event["run_token"],
                Jsonb(event["phase_timings"]),
                event["error_type"],
            ),
        )

    @staticmethod
    def _write_request(cur: psycopg.Cursor, event: dict) -> None:
        cur.execute(
            """
            INSERT INTO performance_requests (
                request_started_at, endpoint, method, status_code,
                duration_ms, is_slow, is_sampled, worker_id,
                room_id, phase_timings, db_query_count, db_time_ms,
                db_max_query_ms, workload_metrics
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                event["request_started_at"],
                event["endpoint"],
                event["method"],
                event["status_code"],
                event["duration_ms"],
                event["is_slow"],
                event["is_sampled"],
                event["worker_id"],
                event.get("room_id"),
                Jsonb(event.get("phase_timings") or {}),
                event.get("db_query_count"),
                event.get("db_time_ms"),
                event.get("db_max_query_ms"),
                Jsonb(event.get("workload_metrics") or {}),
            ),
        )

    def _warn_rate_limited(self, message: str, *args: object, exc_info: bool = False) -> None:
        now = time.monotonic()
        if now - self._last_warning_at < _WARNING_INTERVAL_SECONDS:
            return
        self._last_warning_at = now
        logger.warning(message, *args, exc_info=exc_info)


_CLIENT: PerformanceMetricsClient | None = None
_CLIENT_LOCK = threading.Lock()


def get_performance_metrics() -> PerformanceMetricsClient:
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            _CLIENT = PerformanceMetricsClient()
            atexit.register(_CLIENT.close)
    return _CLIENT
