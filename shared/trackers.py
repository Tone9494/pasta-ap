import logging
from urllib.parse import urlparse

from database.tracker_hosts import TrackerHostLookupError, tracker_host_exists


logger = logging.getLogger("shared.trackers")
PRIMARY_TRACKER_HOST = "archipelago.gg"


def is_allowed_tracker_host(hostname: str, *, connection=None) -> bool:
    host = (hostname or "").strip().lower()
    if not host:
        return False
    if host == PRIMARY_TRACKER_HOST:
        return True
    return tracker_host_exists(host, connection=connection)


def extract_tracker_uid(tracker_url: str) -> str:
    parsed = urlparse((tracker_url or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return ""
    tracker_path = (parsed.path or "").strip()
    if not tracker_path.startswith("/tracker/"):
        return ""
    return tracker_path[len("/tracker/") :].strip().strip("/")


def get_allowed_tracker_host(tracker_link: str, *, connection=None) -> str:
    parsed = urlparse((tracker_link or "").strip())
    host = (parsed.hostname or "").strip().lower()
    if not parsed.scheme or not parsed.netloc or not host:
        return ""
    if parsed.scheme.lower() != "https":
        return ""
    if not is_allowed_tracker_host(host, connection=connection):
        logger.warning("Blocked tracker_link host '%s'.", host)
        return ""
    return host


def build_tracker_api_url(tracker_link: str, tracker_uid: str = "", *, connection=None) -> str:
    uid = (tracker_uid or "").strip() or extract_tracker_uid(tracker_link)
    host = get_allowed_tracker_host(tracker_link, connection=connection)
    return f"https://{host}/api/tracker/{uid}" if host and uid else ""


def build_static_tracker_api_url(tracker_link: str, tracker_uid: str = "", *, connection=None) -> str:
    uid = (tracker_uid or "").strip() or extract_tracker_uid(tracker_link)
    host = get_allowed_tracker_host(tracker_link, connection=connection)
    return f"https://{host}/api/static_tracker/{uid}" if host and uid else ""


def build_ap_server_url(tracker_link: str, room_port: int, *, connection=None) -> str:
    host = get_allowed_tracker_host(tracker_link, connection=connection)
    if not host:
        raise RuntimeError("tracker_link has no valid allowed HTTPS host.")
    return f"wss://{host}:{int(room_port)}"
