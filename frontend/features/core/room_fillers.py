"""User and admin actions for marking and returning filler checks."""

from sqlalchemy import text

from features.core import room_claims, room_live_updates
from database import room_tables
from database.db import session_scope


def mark_masterdata_row_filler_for_user(
    discord_user_id: str, room_id: int, row_id: int, mark_status: str = "Filler",
) -> tuple[bool, str]:
    discord_user_id_clean = (discord_user_id or "").strip()
    if not discord_user_id_clean:
        return False, "Please log in."
    if int(room_id) < 1 or int(row_id) < 1:
        return False, "Invalid room or item."
    if mark_status not in {"Filler", "Bugged"}:
        return False, "Invalid marking status."

    with session_scope() as db_session:
        if not room_claims.room_has_name(db_session, int(room_id)):
            return False, "Room cannot be modified."

        row = db_session.execute(
            text(
                f"""
                SELECT id, finder, progression
                FROM "{room_tables.master_view_name(room_id)}"
                WHERE room_id = :room_id AND id = :row_id
                LIMIT 1
                """
            ),
            {"room_id": int(room_id), "row_id": int(row_id)},
        ).mappings().first()
        if row is None:
            return False, "Item not found."

        finder_value = str(row["finder"] or "").strip()
        if not finder_value:
            return False, "Item has no claimable slot."

        slot_is_claimed_by_user = db_session.execute(
            text(
                """
                SELECT 1
                FROM room_players
                WHERE claimed_by_discord_id = :discord_user_id
                  AND room_id = :room_id
                  AND player_slotname = :slotname
                  AND is_claimable = TRUE
                LIMIT 1
                """
            ),
            {
                "discord_user_id": discord_user_id_clean,
                "room_id": int(room_id),
                "slotname": finder_value,
            },
        ).first()
        if slot_is_claimed_by_user is None:
            return False, "You can only mark items for your claimed slots."

        if not _set_filler_flag(db_session, room_id, row_id, True, mark_status):
            return False, "Item not found."
        return True, "Item marked as bugged." if mark_status == "Bugged" else "Item marked as filler."


def _set_filler_flag(db_session, room_id: int, row_id: int, marked: bool, mark_status: str = "Filler") -> bool:
    # Lock the target once, retaining idempotent success without publishing no-ops.
    result = db_session.execute(
        text(
            f"""
            WITH target AS MATERIALIZED (
                SELECT id,
                       CASE
                           WHEN check_status IN ('Open', 'Filler', 'Bugged') THEN
                               CASE WHEN NOT :marked THEN 'Open'
                                    WHEN :mark_status = 'Bugged' THEN 'Bugged'
                                    WHEN check_status = 'Bugged' THEN 'Bugged'
                                    ELSE 'Filler' END
                           ELSE check_status
                       END AS next_status
                FROM "{room_tables.master_table_name(room_id)}"
                WHERE room_id = :room_id AND id = :row_id
                FOR UPDATE
            ), updated AS (
                UPDATE "{room_tables.master_table_name(room_id)}" AS item
                SET check_status = target.next_status
                FROM target
                WHERE item.room_id = :room_id AND item.id = target.id
                  AND item.check_status IS DISTINCT FROM target.next_status
                RETURNING item.id
            )
            SELECT id, EXISTS (SELECT 1 FROM updated) AS changed FROM target
            """
        ),
        {"room_id": int(room_id), "row_id": int(row_id), "marked": bool(marked), "mark_status": mark_status},
    ).mappings().first()
    if result is None:
        return False
    if result["changed"]:
        room_live_updates.bump_room_view_revision(db_session, room_id)
    return True


def mark_masterdata_row_filler_for_admin(room_id: int, row_id: int, mark_status: str = "Filler") -> tuple[bool, str]:
    if int(room_id) < 1 or int(row_id) < 1:
        return False, "Invalid room or item."
    if mark_status not in {"Filler", "Bugged"}:
        return False, "Invalid marking status."
    with session_scope() as db_session:
        if not _set_filler_flag(db_session, room_id, row_id, True, mark_status):
            return False, "Item not found."
    return True, "Item marked as bugged." if mark_status == "Bugged" else "Item marked as filler."


def return_marked_filler_for_user(discord_user_id: str, room_id: int, row_id: int) -> tuple[bool, str]:
    discord_user_id_clean = (discord_user_id or "").strip()
    if not discord_user_id_clean:
        return False, "Please log in."
    if int(room_id) < 1 or int(row_id) < 1:
        return False, "Invalid room or item."

    with session_scope() as db_session:
        if not room_claims.room_has_name(db_session, int(room_id)):
            return False, "Room cannot be modified."

        result = db_session.execute(
            text(
                f"""
                UPDATE "{room_tables.master_table_name(room_id)}" AS room_item
                SET check_status = 'Open'
                FROM room_players AS finder_player
                WHERE room_item.room_id = :room_id AND room_item.id = :row_id
                  AND room_item.check_status IN ('Filler', 'Bugged')
                  AND finder_player.id = room_item.finder_player_id
                  AND finder_player.room_id = :room_id
                  AND finder_player.is_claimable = TRUE
                  AND finder_player.claimed_by_discord_id = :discord_user_id
                RETURNING room_item.id
                """
            ),
            {
                "row_id": int(row_id),
                "room_id": int(room_id),
                "discord_user_id": discord_user_id_clean,
            },
        )
        if result.first() is None:
            return False, "You can only return marked fillers for your claimed slots."
        room_live_updates.bump_room_view_revision(db_session, room_id)
    return True, "Filler returned to open locations."


def review_pending_admin_filler(room_id: int, row_id: int, decision: str) -> tuple[bool, str]:
    if int(room_id) < 1 or int(row_id) < 1:
        return False, "Invalid room or item."

    decision_clean = (decision or "").strip().lower()
    if decision_clean not in {"confirm", "reject"}:
        return False, "Invalid decision."

    with session_scope() as db_session:
        if not _set_filler_flag(db_session, room_id, row_id, decision_clean == "confirm"):
            return False, "Item not found."
    return True, "Filler confirmed." if decision_clean == "confirm" else "Filler rejected."
