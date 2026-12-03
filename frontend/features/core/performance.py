from contextlib import contextmanager
from contextvars import ContextVar
import logging
import time
from typing import Iterator

from sqlalchemy import event
from sqlalchemy.engine import Engine

from shared.performance_metrics import RequestMeasurement, get_performance_metrics


logger = logging.getLogger(__name__)
_CURRENT_REQUEST_MEASUREMENT: ContextVar[RequestMeasurement | None] = ContextVar(
    "current_performance_request_measurement",
    default=None,
)
_QUERY_START_ATTRIBUTE = "_pasta_performance_query_start_ns"


def register_database_query_measurement(engine: Engine) -> None:
    for event_name, listener in (
        ("before_cursor_execute", _start_database_query_measurement),
        ("after_cursor_execute", _record_database_query_measurement),
        ("handle_error", _record_failed_database_query_measurement),
    ):
        if not event.contains(engine, event_name, listener):
            event.listen(engine, event_name, listener)


def _finish_database_query_measurement(execution_context) -> None:
    try:
        if execution_context is None:
            return
        started_ns = getattr(execution_context, _QUERY_START_ATTRIBUTE, None)
        if started_ns is None:
            return
        setattr(execution_context, _QUERY_START_ATTRIBUTE, None)
        record_request_database_query(time.perf_counter_ns() - int(started_ns))
    except Exception:
        return


def _start_database_query_measurement(
    _connection,
    _cursor,
    _statement,
    _parameters,
    execution_context,
    _executemany,
) -> None:
    try:
        if request_measurement_active():
            setattr(execution_context, _QUERY_START_ATTRIBUTE, time.perf_counter_ns())
    except Exception:
        return


def _record_database_query_measurement(
    _connection,
    _cursor,
    _statement,
    _parameters,
    execution_context,
    _executemany,
) -> None:
    _finish_database_query_measurement(execution_context)


def _record_failed_database_query_measurement(exception_context) -> None:
    _finish_database_query_measurement(exception_context.execution_context)


def record_job_requested(
    *,
    room_id: int,
    job_type: str,
    trigger_source: str,
) -> None:
    try:
        get_performance_metrics().record_job_requested(
            job_type,
            room_id=int(room_id),
            trigger_source=trigger_source,
        )
    except Exception:
        logger.warning(
            "Could not enqueue requested performance job room_id=%s job_type=%s.",
            room_id,
            job_type,
            exc_info=True,
        )


def start_request_measurement():
    measurement = get_performance_metrics().start_request()
    _CURRENT_REQUEST_MEASUREMENT.set(measurement)
    return measurement


def clear_request_measurement() -> None:
    _CURRENT_REQUEST_MEASUREMENT.set(None)


def request_measurement_active() -> bool:
    return _CURRENT_REQUEST_MEASUREMENT.get() is not None


@contextmanager
def request_phase(name: str) -> Iterator[None]:
    measurement = _CURRENT_REQUEST_MEASUREMENT.get()
    if measurement is None:
        yield
        return
    with measurement.phase(name):
        yield


def set_request_room_id(room_id: int | None) -> None:
    measurement = _CURRENT_REQUEST_MEASUREMENT.get()
    if measurement is not None:
        measurement.set_room_id(room_id)


def set_request_workload_metric(name: str, value: int | None) -> None:
    measurement = _CURRENT_REQUEST_MEASUREMENT.get()
    if measurement is not None:
        measurement.set_workload_metric(name, value)


def record_request_database_query(duration_ns: int) -> None:
    measurement = _CURRENT_REQUEST_MEASUREMENT.get()
    if measurement is not None:
        measurement.record_database_query(duration_ns)


def finish_request_measurement(measurement, *, endpoint: str, method: str, status_code: int) -> None:
    try:
        get_performance_metrics().finish_request(
            measurement,
            endpoint=endpoint,
            method=method,
            status_code=status_code,
        )
    finally:
        clear_request_measurement()
