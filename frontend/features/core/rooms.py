import logging
from collections.abc import Callable
from secrets import token_urlsafe

from sqlalchemy import text

from features.core import checks, performance, room_live_updates, room_settings
from database import room_tables
from database.db import session_scope
from database.models import DiscordUser, TrackerLink, TrackerRoomFollower, tracked_rooms_done

logger = logging.getLogger(__name__)


def upsert_discord_user(user: dict) -> None:
    discord_id = str(user.get("id") or "").strip()
    if not discord_id:
        return

    global_name = str(user.get("global_name") or "")
    username = user.get("username") or ""

    with session_scope() as db_session:
        existing = db_session.query(DiscordUser).filter(DiscordUser.discord_id == discord_id).first()
        if existing:
            existing.global_name = global_name
            existing.username = username
        else:
            db_session.add(
                DiscordUser(
                    discord_id=discord_id,
                    global_name=global_name,
                    username=username,
                    can_create_room=True,
                )
            )


def can_user_create_room(discord_id: str) -> bool:
    discord_id_clean = (discord_id or "").strip()
    if not discord_id_clean:
        return False

    with session_scope() as db_session:
        user = db_session.query(DiscordUser).filter(DiscordUser.discord_id == discord_id_clean).first()
        if not user:
            return False
        return bool(user.can_create_room)

def _generate_unique_tracker_seed(db_session) -> str:
    while True:
        candidate = token_urlsafe(24)
        exists = db_session.query(TrackerLink.id).filter(TrackerLink.seed == candidate).first()
        if not exists:
            return candidate


def _tracker_link_to_dict(record: TrackerLink) -> dict:
    return {
        "id": record.id,
        "seed": record.seed,
        "tracker_link": record.tracker_link,
        "created_by_discord_id": record.created_by_discord_id,
        "created_at": record.created_at,
        "room_name": record.room_name,
        "room_status": record.room_status,
    }


def create_tracker_link_entry(
    tracker_link: str,
    created_by_discord_id: str,
    room_name: str | None = None,
    room_status: str = "new",
) -> str | None:
    tracker_link_clean = tracker_link.strip()
    created_by_clean = created_by_discord_id.strip()
    room_name_clean = (room_name or "").strip() or None
    room_status_clean = (room_status or "").strip() or "new"

    if not tracker_link_clean or not created_by_clean:
        return None

    with session_scope() as db_session:
        seed = _generate_unique_tracker_seed(db_session)
        tracker_row = TrackerLink(
            seed=seed,
            tracker_link=tracker_link_clean,
            created_by_discord_id=created_by_clean,
            room_name=room_name_clean,
            room_status=room_status_clean,
        )
        db_session.add(tracker_row)
        db_session.flush()
        if tracker_row.id is None:
            raise RuntimeError("Failed to persist tracker room id.")
        db_session.add(
            TrackerRoomFollower(
                room_id=tracker_row.id,
                discord_user=created_by_clean,
                is_admin=True,
            )
        )
        tracker_uid = checks.extract_tracker_uid(tracker_link_clean)
        if not tracker_uid:
            logger.warning(
                "Could not extract tracker UID while creating room_options row for room_id=%s link=%s",
                tracker_row.id,
                tracker_link_clean,
            )
        else:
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
                        is_private
                    )
                    VALUES (:room_id, :tracker_uid, FALSE, 1, FALSE, FALSE, FALSE, FALSE)
                    ON CONFLICT (room_id) DO UPDATE
                        SET tracker_uid = EXCLUDED.tracker_uid
                    """
                ),
                {
                    "room_id": int(tracker_row.id),
                    "tracker_uid": tracker_uid,
                },
            )
        if room_status_clean == "new":
            performance.record_job_requested(
                room_id=int(tracker_row.id),
                job_type="generate",
                trigger_source="manual",
            )
        return seed


def get_room_id_by_seed(room_seed: str) -> int | None:
    with session_scope() as db_session:
        row = db_session.query(TrackerLink.id).filter(TrackerLink.seed == room_seed).first()
        return int(row[0]) if row is not None else None


def publish_new_room_upload(room_id: int, publish_upload: Callable[[], None]) -> bool:
    with session_scope() as db_session:
        row = db_session.query(TrackerLink).filter(TrackerLink.id == int(room_id)).with_for_update().first()
        if row is None or row.room_status != "new":
            return False
        publish_upload()
    return True


def mark_new_room_upload_failed(room_id: int, message: str) -> bool:
    with session_scope() as db_session:
        result = db_session.execute(
            text(
                """
                UPDATE tracked_rooms
                SET room_status = 'failed', generation_error = :message
                WHERE id = :room_id AND room_status = 'new'
                """
            ),
            {"room_id": int(room_id), "message": message[:512]},
        )
        return result.rowcount > 0


def get_tracker_link_by_tracker_link(tracker_link: str) -> dict | None:
    tracker_link_clean = tracker_link.strip()
    if not tracker_link_clean:
        return None

    with session_scope() as db_session:
        existing = (
            db_session.query(TrackerLink)
            .filter(TrackerLink.tracker_link == tracker_link_clean)
            .order_by(TrackerLink.id.desc())
            .first()
        )
        if not existing:
            return None
        room = _tracker_link_to_dict(existing)
        with room_live_updates.strict_reads():
            room.update(room_settings.get_room_options_for_room_id(db_session, int(existing.id)))
        return room


def reset_failed_room_for_retry(
    room_id: int, *, publish_upload: Callable[[], None] | None = None,
) -> bool:
    room_id_value = int(room_id)
    if room_id_value < 1:
        return False

    with session_scope() as db_session:
        row = db_session.query(TrackerLink).filter(TrackerLink.id == room_id_value).with_for_update().first()
        if not row:
            return False
        if str(row.room_status or "").strip().lower() != "failed":
            return False
        if publish_upload is not None:
            publish_upload()
        row.room_status = "new"
        row.generation_error = None
        performance.record_job_requested(
            room_id=room_id_value,
            job_type="generate",
            trigger_source="manual_retry",
        )
    return True


def get_room_view_context(room_seed: str, viewer_discord_id: str = "") -> dict | None:
    room_seed_clean = (room_seed or "").strip()
    if not room_seed_clean:
        return None

    viewer_discord_id_clean = (viewer_discord_id or "").strip()
    with session_scope() as db_session:
        room_join_row = (
            db_session.query(TrackerLink, DiscordUser)
            .outerjoin(DiscordUser, TrackerLink.created_by_discord_id == DiscordUser.discord_id)
            .filter(TrackerLink.seed == room_seed_clean)
            .first()
        )
        if not room_join_row:
            return None

        room_row, creator_row = room_join_row
        room = _tracker_link_to_dict(room_row)
        room.update(room_settings.get_room_options_for_room_id(db_session, int(room_row.id)))

        creator_username = room["created_by_discord_id"]
        if creator_row is not None:
            creator_username = (creator_row.global_name or creator_row.username or creator_username).strip() or creator_username

        is_admin = False
        is_follower = False
        if viewer_discord_id_clean:
            admin_row = (
                db_session.query(TrackerRoomFollower.is_admin)
                .join(TrackerLink, TrackerRoomFollower.room_id == TrackerLink.id)
                .filter(
                    TrackerLink.seed == room_seed_clean,
                    TrackerRoomFollower.discord_user == viewer_discord_id_clean,
                )
                .first()
            )
            if admin_row is not None:
                is_admin = bool(admin_row[0])
                is_follower = True

        room["creator_username"] = creator_username
        room["is_admin"] = is_admin
        room["is_follower"] = is_follower
        room["room_name_display"] = (room.get("room_name") or "").strip() or "Temp Room"
        room["minimal_sphere_shown"] = room.get("minimal_sphere_shown")
        room["show_column_progression"] = bool(room.get("show_column_progression"))
        room["show_column_receiver"] = bool(room.get("show_column_receiver"))
        room["show_column_item"] = bool(room.get("show_column_item"))
        room["is_private"] = bool(room.get("is_private"))
        room["is_link_only"] = bool(room.get("is_link_only"))
        return room


def get_archived_room_by_seed(room_seed: str) -> dict | None:
    room_seed_clean = (room_seed or "").strip()
    if not room_seed_clean:
        return None

    with session_scope() as db_session:
        row = (
            db_session.execute(
                tracked_rooms_done.select()
                .with_only_columns(
                    tracked_rooms_done.c.id,
                    tracked_rooms_done.c.seed,
                    tracked_rooms_done.c.room_status,
                    tracked_rooms_done.c.done_at,
                )
                .where(tracked_rooms_done.c.seed == room_seed_clean)
                .order_by(tracked_rooms_done.c.done_at.desc())
                .limit(1)
            )
            .mappings()
            .first()
        )
        if not row:
            return None
        return {
            "id": int(row["id"]),
            "seed": str(row["seed"] or ""),
            "room_status": str(row["room_status"] or ""),
            "done_at": row["done_at"],
        }


def reset_failed_room_for_retry_with_new_tracker_link(
    room_id: int, tracker_link: str, *, publish_upload: Callable[[], None] | None = None,
) -> bool:
    room_id_value = int(room_id)
    tracker_link_clean = str(tracker_link or "").strip()
    if room_id_value < 1 or not tracker_link_clean:
        return False

    tracker_uid = checks.extract_tracker_uid(tracker_link_clean)
    if not tracker_uid:
        return False

    with session_scope() as db_session:
        row = db_session.query(TrackerLink).filter(TrackerLink.id == room_id_value).with_for_update().first()
        if not row:
            return False
        if str(row.room_status or "").strip().lower() != "failed":
            return False

        if publish_upload is not None:
            publish_upload()
        row.tracker_link = tracker_link_clean
        row.room_status = "new"
        row.generation_error = None

        db_session.execute(
            text(
                """
                INSERT INTO room_options (room_id, tracker_uid, request_update, minimal_sphere_shown, show_column_progression, show_column_receiver, show_column_item, is_private)
                VALUES (:room_id, :tracker_uid, FALSE, 1, FALSE, FALSE, FALSE, FALSE)
                ON CONFLICT (room_id) DO UPDATE
                    SET tracker_uid = EXCLUDED.tracker_uid
                """
            ),
            {"tracker_uid": tracker_uid, "room_id": room_id_value},
        )
        performance.record_job_requested(
            room_id=room_id_value,
            job_type="generate",
            trigger_source="manual_retry",
        )
    return True


def delete_failed_room_with_generation_data(room_id: int) -> bool:
    room_id_value = int(room_id)
    if room_id_value < 1:
        return False

    table_name = room_tables.master_table_name(room_id_value)
    view_name = room_tables.master_view_name(room_id_value)

    with session_scope() as db_session:
        row = db_session.query(TrackerLink).filter(TrackerLink.id == room_id_value).first()
        if not row:
            return False
        if str(row.room_status or "").strip().lower() != "failed":
            return False

        db_session.execute(text(f'DROP VIEW IF EXISTS "{view_name}"'))
        db_session.execute(text(f'DROP TABLE IF EXISTS "{table_name}"'))
        db_session.delete(row)
    return True


def request_room_delete_for_creator(room_seed: str, discord_user_id: str) -> bool:
    room_seed_clean = (room_seed or "").strip()
    discord_user_id_clean = (discord_user_id or "").strip()
    if not room_seed_clean or not discord_user_id_clean:
        return False

    with session_scope() as db_session:
        row = db_session.query(TrackerLink).filter(TrackerLink.seed == room_seed_clean).first()
        if not row:
            return False
        if str(row.created_by_discord_id or "").strip() != discord_user_id_clean:
            return False

        row.room_status = "delete"
        row.generation_error = None
        performance.record_job_requested(
            room_id=int(row.id),
            job_type="delete",
            trigger_source="manual",
        )
    return True

