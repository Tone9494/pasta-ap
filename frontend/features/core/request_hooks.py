"""Register maintenance, device access and request measurement hooks."""

import logging

from flask import Flask, g, redirect, request, url_for

from features.core import pages, performance

logger = logging.getLogger(__name__)


ROOM_ENDPOINTS_BLOCKED_FOR_SMARTPHONES = {
    "manage_room",
    "manage_room_admins",
    "manage_room_claims",
    "manage_room_roundup",
    "manage_room_release",
    "manage_room_rename",
    "manage_room_delete",
    "manage_room_admin_role",
    "manage_room_claims_admin_delete_slot_claim",
    "manage_room_claims_admin_delete_room_slot_claims",
    "manage_room_claims_sync_cheesy",
    "manage_room_claims_cheesy_sync_status",
    "room_claim_sync_cheesy",
    "room_claim_cheesy_sync_status",
    "room_claim_delete",
    "admin_mark_room_row_filler",
    "admin_review_room_row_filler",
}

TABLET_UA_MARKERS = ("ipad", "tablet", "kindle", "silk", "playbook", "sm-t", "nexus 7", "nexus 10")

SMARTPHONE_UA_MARKERS = ("iphone", "ipod", "windows phone", "mobile", "mobi")


def _is_tablet_user_agent(user_agent: str) -> bool:
    ua = (user_agent or "").lower()
    if not ua:
        return False
    if "android" in ua and "mobile" not in ua:
        return True
    return any(marker in ua for marker in TABLET_UA_MARKERS)


def is_smartphone_user_agent(user_agent: str) -> bool:
    ua = (user_agent or "").lower()
    if not ua:
        return False
    if _is_tablet_user_agent(ua):
        return False
    if "android" in ua and "mobile" in ua:
        return True
    return any(marker in ua for marker in SMARTPHONE_UA_MARKERS)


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
    if endpoint in {"static", "maintenance"}:
        return None

    maintenance_options = pages.get_active_maintenance_options()
    if maintenance_options is None:
        return None

    if request.method in {"GET", "HEAD"}:
        return redirect(url_for("maintenance"))
    return redirect(url_for("maintenance")), 303


def block_smartphones_on_room_pages():
    endpoint = request.endpoint or ""
    if endpoint in {"static", "mobile_not_supported", "maintenance"}:
        return None
    if endpoint not in ROOM_ENDPOINTS_BLOCKED_FOR_SMARTPHONES:
        return None
    if not is_smartphone_user_agent(request.headers.get("User-Agent", "")):
        return None

    if request.method in {"GET", "HEAD"}:
        return redirect(url_for("mobile_not_supported", blocked_path=request.path))
    return "Room pages are currently only available on desktop or tablet devices.", 403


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
    app.before_request(block_smartphones_on_room_pages)
    app.after_request(record_performance_request_measurement)
    app.teardown_request(clear_performance_request_measurement)
