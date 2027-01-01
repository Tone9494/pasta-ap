from flask import url_for
from sqlalchemy import text

from features.core import room_live_updates, room_settings
from database.db import session_scope
from database.models import DiscordUser, TrackerLink, TrackerRoomFollower


def get_followed_rooms_for_user(discord_user_id: str) -> list[dict]:
    discord_user_id_clean = (discord_user_id or "").strip()
    if not discord_user_id_clean:
        return []

    with session_scope() as db_session:
        rows = (
            db_session.query(TrackerRoomFollower, TrackerLink, DiscordUser)
            .join(TrackerLink, TrackerRoomFollower.room_id == TrackerLink.id)
            .outerjoin(DiscordUser, TrackerLink.created_by_discord_id == DiscordUser.discord_id)
            .filter(TrackerRoomFollower.discord_user == discord_user_id_clean)
            .order_by(TrackerLink.created_at.desc())
            .all()
        )

        followed_rooms: list[dict] = []
        for follower_row, room_row, creator_row in rows:
            is_admin = bool(follower_row.is_admin)
            room_options = room_settings.get_room_options_for_room_id(db_session, int(room_row.id))
            if bool(room_options.get("is_private")) and not is_admin:
                continue

            creator_name = room_row.created_by_discord_id
            if creator_row is not None:
                creator_name = (creator_row.global_name or creator_row.username or creator_name).strip() or creator_name

            room_name_value = (room_row.room_name or "").strip() or "Temp Room"
            room_status = (room_row.room_status or "").strip().lower() or "new"
            can_open = room_status in {"ready", "stale"}
            followed_rooms.append(
                {
                    "room_id": int(room_row.id),
                    "room_name": room_name_value,
                    "room_seed": room_row.seed,
                    "room_status": room_status,
                    "tracker_link": str(room_row.tracker_link or "").strip(),
                    "generation_error": str(room_row.generation_error or "").strip(),
                    "creator_username": creator_name,
                    "is_admin": is_admin,
                    "is_private": bool(room_options.get("is_private")),
                    "is_link_only": bool(room_options.get("is_link_only")),
                    "can_open": can_open,
                    "room_url": url_for("room_user_all", room_seed=room_row.seed) if can_open else "",
                    "manage_room_url": (
                        url_for("manage_room", room_seed=room_row.seed)
                        if can_open and is_admin
                        else ""
                    ),
                }
            )
        return followed_rooms


def toggle_room_follow_state(room_id: int, user_id: str) -> None:
    with session_scope() as db_session:
        existing = (
            db_session.query(TrackerRoomFollower)
            .filter(
                TrackerRoomFollower.room_id == int(room_id),
                TrackerRoomFollower.discord_user == user_id,
            )
            .first()
        )
        if existing:
            db_session.delete(existing)
        else:
            db_session.add(
                TrackerRoomFollower(
                    room_id=int(room_id),
                    discord_user=user_id,
                    is_admin=False,
                )
            )


def get_room_follower_admin_entries(room_id: int) -> list[dict]:
    if int(room_id) < 1:
        return []

    query = text(
        """
        SELECT
            trf.discord_user AS discord_id,
            trf.is_admin AS is_admin,
            (trf.discord_user = tl.created_by_discord_id) AS is_creator,
            COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, trf.discord_user) AS display_name
        FROM room_followers trf
        JOIN tracked_rooms tl ON tl.id = trf.room_id
        LEFT JOIN discord_users du ON du.discord_id = trf.discord_user
        WHERE trf.room_id = :room_id
        ORDER BY
            CASE
                WHEN trf.discord_user = tl.created_by_discord_id THEN 0
                WHEN trf.is_admin THEN 1
                ELSE 2
            END,
            LOWER(COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, trf.discord_user)) ASC,
            trf.discord_user ASC
        """
    )
    with session_scope() as db_session:
        rows = db_session.execute(query, {"room_id": int(room_id)}).mappings().all()
    return [
        {
            "discord_id": str(row["discord_id"]),
            "display_name": str(row["display_name"]),
            "is_admin": bool(row["is_admin"]),
            "is_creator": bool(row["is_creator"]),
        }
        for row in rows
    ]


def set_room_follower_admin_state(
    actor_discord_user_id: str,
    room_id: int,
    target_discord_user_id: str,
    make_admin: bool,
) -> tuple[bool, str]:
    actor_id_clean = (actor_discord_user_id or "").strip()
    target_id_clean = (target_discord_user_id or "").strip()
    if not actor_id_clean:
        return False, "Please log in."
    if int(room_id) < 1:
        return False, "Room not found."
    if not target_id_clean:
        return False, "Invalid target user."

    with session_scope() as db_session:
        room_row = db_session.query(TrackerLink).filter(TrackerLink.id == int(room_id)).first()
        if not room_row:
            return False, "Room not found."

        creator_id = str(room_row.created_by_discord_id or "").strip()
        actor_admin_row = (
            db_session.query(TrackerRoomFollower)
            .filter(
                TrackerRoomFollower.room_id == int(room_id),
                TrackerRoomFollower.discord_user == actor_id_clean,
            )
            .first()
        )
        if not actor_admin_row or not bool(actor_admin_row.is_admin):
            return False, "Only room admins can manage admin roles."

        follower_row = (
            db_session.query(TrackerRoomFollower)
            .filter(
                TrackerRoomFollower.room_id == int(room_id),
                TrackerRoomFollower.discord_user == target_id_clean,
            )
            .first()
        )
        if not follower_row:
            return False, "Selected user does not follow this room."

        if target_id_clean == creator_id and not make_admin:
            return False, "The room creator cannot be removed as admin."

        if bool(follower_row.is_admin) != bool(make_admin):
            follower_row.is_admin = bool(make_admin)
            room_live_updates.bump_room_view_revision(db_session, room_id)

    return True, "Admin role updated."
