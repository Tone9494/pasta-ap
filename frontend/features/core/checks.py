import logging
import re
from urllib.parse import urlparse, urlunparse

import requests

from shared.trackers import TrackerHostLookupError, is_allowed_tracker_host


logger = logging.getLogger(__name__)


def normalize_tracker_url(raw_url: str) -> str:
    value = (raw_url or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = f"https://{value}"
    parsed = urlparse(value)
    path = (parsed.path or "").strip()
    if path.startswith("/tracker/"):
        tracker_uid = path[len("/tracker/") :].strip().strip("/").split("/", 1)[0].strip()
        if tracker_uid:
            parsed = parsed._replace(path=f"/tracker/{tracker_uid}", params="", query="", fragment="")
            return urlunparse(parsed)
    return value


def _validate_tracker_url_format(url_value: str) -> bool:
    parsed = urlparse(url_value)
    if parsed.scheme.lower() != "https":
        return False
    if not parsed.hostname or parsed.netloc.lower() != parsed.hostname.lower():
        return False
    path = (parsed.path or "").strip()
    if not path.startswith("/tracker/"):
        return False
    tracker_uid = path[len("/tracker/") :].strip().strip("/")
    return bool(re.fullmatch(r"[A-Za-z0-9_-]+", tracker_uid))


def normalize_validate_and_check_tracker_url(raw_url: str, field_name: str) -> tuple[str, str]:
    try:
        normalized = normalize_tracker_url(raw_url)
        parsed = urlparse(normalized)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return "", "Use a link starting with 'https://archipelago.gg/tracker/<id>'"

    if not normalized:
        return "", f"Please enter a {field_name}."

    try:
        if host and not is_allowed_tracker_host(host):
            return "", "This host is not enabled. Please ask on Discord to have it enabled."
    except TrackerHostLookupError:
        logger.exception("Could not check tracker host permissions.")
        return "", "The tracker host could not be checked. Please try again later."

    if not _validate_tracker_url_format(normalized):
        example_host = host or "archipelago.gg"
        return "", f"Use a link starting with 'https://{example_host}/tracker/<id>'"

    room_error = _check_tracker_room(normalized)
    if room_error:
        return "", room_error

    return normalized, ""


def _check_tracker_room(tracker_url: str) -> str:
    parsed = urlparse(tracker_url)
    tracker_uid = extract_tracker_uid(tracker_url)
    api_url = f"https://{parsed.hostname}/api/static_tracker/{tracker_uid}"
    try:
        response = requests.get(api_url, timeout=(3.05, 10), allow_redirects=False)
    except requests.RequestException:
        return "The tracker could not be reached. Please try again later."

    if response.status_code == 404:
        return "This room does not exist or has been deleted."
    if not 200 <= response.status_code < 300:
        return "The tracker could not be reached. Please try again later."
    if "This page is out of logic!" in response.text:
        return "This room does not exist or has been deleted."

    try:
        payload = response.json()
    except ValueError:
        return "The tracker did not return valid room data."
    if not _has_tracker_room_data(payload):
        return "The tracker did not return valid room data."
    return ""


def _has_tracker_room_data(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    player_games = payload.get("player_game")
    player_totals = payload.get("player_locations_total")
    if not isinstance(player_games, list) or not player_games:
        return False
    if not isinstance(player_totals, list) or not player_totals:
        return False

    players: set[int] = set()
    players_with_totals: set[int] = set()
    try:
        for entry in player_games:
            if not isinstance(entry, dict):
                return False
            player = int(entry["player"])
            game = entry["game"]
            if player < 1 or not isinstance(game, str) or not game.strip():
                return False
            players.add(player)
        for entry in player_totals:
            if not isinstance(entry, dict):
                return False
            player = int(entry["player"])
            if player < 1 or int(entry["total_locations"]) < 0:
                return False
            players_with_totals.add(player)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return players.issubset(players_with_totals)


def extract_tracker_uid(tracker_link: str) -> str:
    tracker_link_clean = (tracker_link or "").strip()
    if not tracker_link_clean:
        return ""
    if "://" not in tracker_link_clean:
        tracker_link_clean = f"https://{tracker_link_clean}"

    parsed = urlparse(tracker_link_clean)
    if not parsed.scheme or not parsed.netloc:
        return ""

    path = (parsed.path or "").strip()
    if not path.startswith("/tracker/"):
        return ""

    return path[len("/tracker/") :].strip().strip("/")
