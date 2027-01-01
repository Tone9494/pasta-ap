"""Room view revisions and tab-local filters for incremental room updates."""

from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json

from sqlalchemy import text

from features.core import room_filters


def bump_room_view_revision(db_session, room_id: int) -> None:
    """Publish a view change in the caller's existing transaction."""
    result = db_session.execute(
        text("UPDATE room_options SET view_revision = view_revision + 1 WHERE room_id = :room_id"),
        {"room_id": int(room_id)},
    )
    if result.rowcount == 0:
        raise RuntimeError("Room options missing while publishing a room change.")


VIEW_KINDS = frozenset({"user_all", "user_marked", "user_collected", "admin_all", "admin_marked", "admin_collected"})


def context_key(room: dict, viewer_id: str) -> str:
    fields = (
        "room_name_display", "creator_username", "room_status", "minimal_sphere_shown",
        "show_column_progression", "show_column_receiver", "show_column_item",
        "is_private", "is_link_only", "user_summary_mode", "in_logic_visibility", "is_admin", "is_follower",
    )
    values = [viewer_id, *[room.get(field) for field in fields]]
    return hashlib.sha256(json.dumps(values, ensure_ascii=True).encode("utf-8")).hexdigest()


def make_filter_state(room_table: dict) -> dict:
    return {
        "sort_by": room_table.get("sort_by", "sphere"),
        "sort_dir": room_table.get("sort_dir", "asc"),
        "filter_sphere_min": room_table.get("filter_sphere_min", ""),
        "filter_sphere_max": room_table.get("live_sphere_max", ""),
        "filter_progression_values": room_table.get("filter_progression_values", []),
        "filter_slot_match": room_table.get("filter_slot_match", "both"),
        "filter_logic": room_table.get("filter_logic", "all"),
        "summary_progression": bool(room_table.get("summary_progression")),
        "summary_in_logic": bool(room_table.get("summary_in_logic")),
        "live_finders": list(room_table.get("filter_finders", [])),
        "live_all_finders": bool(room_table.get("filter_finder_all")),
    }


def validate_filter_state(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("Invalid filters.")
    logic = raw.get("filter_logic", "all")
    if logic not in room_filters.LOGIC_FILTERS:
        raise ValueError("Invalid logic filter.")
    state = {"filter_logic": logic}
    for key in ("sort_by", "sort_dir", "filter_sphere_min", "filter_sphere_max", "filter_slot_match"):
        value = raw.get(key, "")
        if not isinstance(value, str) or len(value) > 32:
            raise ValueError("Invalid filter value.")
        if key.startswith("filter_sphere_"):
            room_filters.parse_sphere_filter(value)
            value = value.strip()
        state[key] = value
    for key in ("live_finders", "filter_progression_values"):
        values = raw.get(key, [])
        if not isinstance(values, list) or len(values) > 10000:
            raise ValueError("Invalid filter selection.")
        if any(not isinstance(value, str) or len(value) > 255 for value in values):
            raise ValueError("Invalid filter selection.")
        state[key] = list(dict.fromkeys(values))
    for key in ("summary_progression", "summary_in_logic", "live_all_finders"):
        value = raw.get(key, False)
        if not isinstance(value, bool):
            raise ValueError("Invalid filter toggle.")
        state[key] = value
    return state


_STRICT_READS = ContextVar("room_live_strict_reads", default=False)


@contextmanager
def strict_reads():
    token = _STRICT_READS.set(True)
    try:
        yield
    finally:
        _STRICT_READS.reset(token)


def strict_reads_enabled() -> bool:
    return _STRICT_READS.get()
