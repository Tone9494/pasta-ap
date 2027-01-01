"""Register maintenance and request measurement hooks."""

import logging

from flask import Flask, g, redirect, request, url_for

from features.core import pages, performance

logger = logging.getLogger(__name__)


def should_measure_performance_endpoint(endpoint: str) -> bool:
    return (
        endpoint
        in {
            "index",
            "dashboard",
            "dashboard_followed_rooms",
            "open_tracker_room",
            "create_tracker_room",
            "create_failed_tracker_room",
            "delete_failed_tracker_room",
        }
        or endpoint.startswith("room_")
        or endpoint.startswith("manage_room")
    )


def begin_performance_request_measurement():
    endpoint = request.endpoint or "unmatched"
    if not should_measure_performance_endpoint(endpoint):
        g.performance_request_measurement = None
        performance.clear_request_measurement()
        return
    try:
        g.performance_request_measurement = performance.start_request_measurement()
    except Exception:
        g.performance_request_measurement = None
        logger.warning("Could not start frontend performance request measurement.", exc_info=True)


def redirect_during_maintenance():
    endpoint = request.endpoint or ""
    if endpoint in {"static", "maintenance", "login", "callback", "logout"}:
        return None

    maintenance_options = pages.get_active_maintenance_options(viewer_id=pages.get_viewer_id())
    if maintenance_options is None:
        return None
    if maintenance_options.get("is_superuser"):
        g.maintenance_bypass = True
        return None

    if request.method in {"GET", "HEAD"}:
        return redirect(url_for("maintenance"))
    return redirect(url_for("maintenance")), 303


def record_performance_request_measurement(response):
    endpoint = request.endpoint or "unmatched"
    if endpoint in {"room_refresh_status", "room_live_data", "room_request_refresh"}:
        response.headers["Cache-Control"] = "no-store"
    if should_measure_performance_endpoint(endpoint):
        try:
            performance.finish_request_measurement(
                getattr(g, "performance_request_measurement", None),
                endpoint=endpoint,
                method=request.method,
                status_code=response.status_code,
            )
        except Exception:
            logger.warning("Could not enqueue frontend performance request measurement.", exc_info=True)
            performance.clear_request_measurement()
    else:
        performance.clear_request_measurement()
    return response


def clear_performance_request_measurement(_error):
    performance.clear_request_measurement()


def register(app: Flask) -> None:
    """Install hooks in their request-processing order."""
    app.before_request(begin_performance_request_measurement)
    app.before_request(redirect_during_maintenance)
    app.after_request(record_performance_request_measurement)
    app.teardown_request(clear_performance_request_measurement)
