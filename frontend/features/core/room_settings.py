import logging
from typing import TypedDict

from sqlalchemy import text

from features.core import checks, room_live_updates, room_spheres
from database.db import session_scope
from database.models import TrackerLink


logger = logging.getLogger(__name__)
ROOM_VISIBILITY_MODES = frozenset({"public", "link_only", "private"})
IN_LOGIC_VISIBILITY_MODES = frozenset({"disabled", "highlight_only", "show_all_in_logic"})


class RoomOptions(TypedDict):
    minimal_sphere_shown: int | None
    show_column_progression: bool
    show_column_receiver: bool
    show_column_item: bool
    is_private: bool
    is_link_only: bool
    user_summary_mode: str
    in_logic_visibility: str


class RoomOptionsReadError(RuntimeError):
    """Room options could not be read for an access decision."""


def _default_room_options() -> RoomOptions:
    return {
        "minimal_sphere_shown": 1,
        "show_column_progression": False,
        "show_column_receiver": False,
        "show_column_item": False,
        "is_private": False,
        "is_link_only": False,
        "user_summary_mode": "standard",
        "in_logic_visibility": "disabled",
    }


def get_room_options_for_room_id(db_session, room_id: int) -> RoomOptions:
    try:
        row = db_session.execute(
            text(
                """
                SELECT
                    minimal_sphere_shown,
                    show_column_progression,
                    show_column_receiver,
                    show_column_item,
                    is_private,
                    is_link_only,
                    user_summary_mode,
                    in_logic_visibility
                FROM room_options
                WHERE room_id = :room_id
                """
            ),
            {"room_id": int(room_id)},
        ).mappings().first()
    except Exception as exc:
        logger.warning("Could not load room options for room_id=%s", room_id, exc_info=True)
        raise RoomOptionsReadError("Room options could not be loaded.") from exc
    if not row:
        return _default_room_options()
    return {
        "minimal_sphere_shown": (
            int(row.get("minimal_sphere_shown"))
            if row.get("minimal_sphere_shown") is not None
            else None
        ),
        "show_column_progression": bool(row.get("show_column_progression")),
        "show_column_receiver": bool(row.get("show_column_receiver")),
        "show_column_item": bool(row.get("show_column_item")),
        "is_private": bool(row.get("is_private")),
        "is_link_only": bool(row.get("is_link_only")),
        "user_summary_mode": room_spheres.normalize_user_summary_mode(row.get("user_summary_mode")),
        "in_logic_visibility": row.get("in_logic_visibility") or "disabled",
    }


def rename_room_name(
    room_seed: str,
    room_name_value: str | None,
    minimal_sphere_shown_value: int | None = None,
    show_column_progression: bool | None = None,
    show_column_receiver: bool | None = None,
    show_column_item: bool | None = None,
    is_private: bool | None = None,
    user_summary_mode: str | None = None,
    is_link_only: bool | None = None,
    in_logic_visibility: str | None = None,
) -> bool:
    if in_logic_visibility is not None and in_logic_visibility not in IN_LOGIC_VISIBILITY_MODES:
        raise ValueError("Invalid In Logic visibility")
    if user_summary_mode is not None and user_summary_mode not in room_spheres.USER_SUMMARY_MODES:
        raise ValueError("Invalid user summary mode")
    if is_private and is_link_only:
        raise ValueError("A room cannot be private and link only")
    if is_private:
        is_link_only = False
    elif is_link_only:
        is_private = False
    with session_scope() as db_session:
        row = db_session.query(TrackerLink).filter(TrackerLink.seed == room_seed).first()
        if not row:
            return False
        name_changed = row.room_name != room_name_value
        row.room_name = room_name_value
        with room_live_updates.strict_reads():
            current_options = get_room_options_for_room_id(db_session, int(row.id))
        options_changed = any(
            requested is not None and requested != current_options[key]
            for key, requested in (
                ("minimal_sphere_shown", minimal_sphere_shown_value),
                ("show_column_progression", show_column_progression),
                ("show_column_receiver", show_column_receiver),
                ("show_column_item", show_column_item),
                ("is_private", is_private),
                ("is_link_only", is_link_only),
                ("user_summary_mode", user_summary_mode),
                ("in_logic_visibility", in_logic_visibility),
            )
        )
        tracker_uid = checks.extract_tracker_uid(str(row.tracker_link or ""))
        if tracker_uid:
            db_session.execute(
                text(
                    """
                    INSERT INTO room_options (
                        room_id,
                        tracker_uid,
                        request_update,
                        minimal_sphere_shown,
                        show_column_progression,
                        show_column_receiver,
                        show_column_item,
                        is_private,
                        is_link_only,
                        user_summary_mode,
                        in_logic_visibility
                    )
                    VALUES (
                        :room_id,
                        :tracker_uid,
                        FALSE,
                        :minimal_sphere_shown,
                        :show_column_progression,
                        :show_column_receiver,
                        :show_column_item,
                        :is_private,
                        :is_link_only,
                        :user_summary_mode,
                        :in_logic_visibility
                    )
                    ON CONFLICT (room_id) DO UPDATE
                        SET tracker_uid = EXCLUDED.tracker_uid,
                            minimal_sphere_shown = EXCLUDED.minimal_sphere_shown,
                            show_column_progression = EXCLUDED.show_column_progression,
                            show_column_receiver = EXCLUDED.show_column_receiver,
                            show_column_item = EXCLUDED.show_column_item,
                            is_private = EXCLUDED.is_private,
                            is_link_only = EXCLUDED.is_link_only,
                            user_summary_mode = EXCLUDED.user_summary_mode,
                            in_logic_visibility = EXCLUDED.in_logic_visibility
                    """
                ),
                {
                    "room_id": int(row.id),
                    "tracker_uid": tracker_uid,
                    "in_logic_visibility": in_logic_visibility or current_options["in_logic_visibility"],
                    "minimal_sphere_shown": (
                        int(minimal_sphere_shown_value)
                        if minimal_sphere_shown_value is not None
                        else current_options["minimal_sphere_shown"]
                    ),
                    "show_column_progression": (
                        bool(show_column_progression)
                        if show_column_progression is not None
                        else bool(current_options["show_column_progression"])
                    ),
                    "show_column_receiver": (
                        bool(show_column_receiver)
                        if show_column_receiver is not None
                        else bool(current_options["show_column_receiver"])
                    ),
                    "show_column_item": (
                        bool(show_column_item)
                        if show_column_item is not None
                        else bool(current_options["show_column_item"])
                    ),
                    "is_private": (
                        bool(is_private)
                        if is_private is not None
                        else bool(current_options["is_private"])
                    ),
                    "is_link_only": (
                        bool(is_link_only) if is_link_only is not None
                        else bool(current_options["is_link_only"])
                    ),
                    "user_summary_mode": (
                        user_summary_mode if user_summary_mode is not None
                        else current_options["user_summary_mode"]
                    ),
                },
            )
        if name_changed or options_changed:
            room_live_updates.bump_room_view_revision(db_session, int(row.id))
    return True
