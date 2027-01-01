"""Slot claims, claim lists and room permission checks."""

import logging
from collections import Counter

from sqlalchemy import text

from features.core import room_live_updates
from database.db import session_scope


logger = logging.getLogger(__name__)


def get_slot_claims_for_user(discord_user_id: str) -> list[dict]:
    discord_user_id_clean = (discord_user_id or "").strip()
    if not discord_user_id_clean:
        return []

    query = text(
        """
        SELECT
            p.room_id AS room_id,
            tl.room_name AS room_name,
            p.player_slotname AS slotname
        FROM room_players p
        JOIN tracked_rooms tl ON tl.id = p.room_id
        WHERE p.claimed_by_discord_id = :discord_user_id
          AND p.is_claimable = TRUE
        GROUP BY p.room_id, tl.room_name, p.player_slotname
        ORDER BY LOWER(COALESCE(tl.room_name, '')) ASC, LOWER(p.player_slotname) ASC
        """
    )
    with session_scope() as db_session:
        rows = db_session.execute(query, {"discord_user_id": discord_user_id_clean}).mappings().all()
    return [
        {
            "room_id": int(row["room_id"]),
            "room_name": (str(row["room_name"]) if row["room_name"] is not None else ""),
            "slotname": str(row["slotname"]),
        }
        for row in rows
    ]


def get_admin_room_slot_claims_for_user(discord_user_id: str) -> list[dict]:
    discord_user_id_clean = (discord_user_id or "").strip()
    if not discord_user_id_clean:
        return []

    query = text(
        """
        SELECT
            p.room_id AS room_id,
            tl.room_name AS room_name,
            p.claimed_by_discord_id AS claim_discord_id,
            COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, p.claimed_by_discord_id) AS claim_username,
            p.player_slotname AS slotname
        FROM room_followers trf
        JOIN tracked_rooms tl ON tl.id = trf.room_id
        JOIN room_players p ON p.room_id = trf.room_id
        LEFT JOIN discord_users du ON du.discord_id = p.claimed_by_discord_id
        WHERE trf.discord_user = :discord_user_id
          AND trf.is_admin = TRUE
          AND p.is_claimable = TRUE
          AND p.claimed_by_discord_id IS NOT NULL
        GROUP BY
            p.room_id,
            tl.room_name,
            p.claimed_by_discord_id,
            COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, p.claimed_by_discord_id),
            p.player_slotname
        ORDER BY
            LOWER(COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, p.claimed_by_discord_id)) ASC,
            COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, p.claimed_by_discord_id) ASC,
            LOWER(COALESCE(p.player_slotname, '')) ASC,
            COALESCE(p.player_slotname, '') ASC
        """
    )
    with session_scope() as db_session:
        rows = db_session.execute(query, {"discord_user_id": discord_user_id_clean}).mappings().all()
    return [
        {
            "room_id": int(row["room_id"]),
            "room_name": (str(row["room_name"]) if row["room_name"] is not None else ""),
            "claim_discord_id": str(row["claim_discord_id"]),
            "claim_username": str(row["claim_username"]),
            "slotname": str(row["slotname"]),
        }
        for row in rows
    ]


def get_claimed_slotnames_for_user_room(discord_user_id: str, room_id: int) -> set[str]:
    discord_user_id_clean = (discord_user_id or "").strip()
    if not discord_user_id_clean or int(room_id) < 1:
        return set()

    query = text(
        """
        SELECT DISTINCT player_slotname AS slotname
        FROM room_players
        WHERE claimed_by_discord_id = :discord_user_id
          AND room_id = :room_id
          AND is_claimable = TRUE
        """
    )
    with session_scope() as db_session:
        rows = db_session.execute(
            query,
            {"discord_user_id": discord_user_id_clean, "room_id": int(room_id)},
        ).mappings().all()
    return {str(row["slotname"]) for row in rows}


def get_room_claim_slot_entries(room_id: int) -> list[dict]:
    if int(room_id) < 1:
        return []

    query = text(
        """
        SELECT
            p.player_slotname AS slotname,
            p.claimed_by_discord_id AS claimed_by_discord_id,
            COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, p.claimed_by_discord_id) AS claim_username
        FROM room_players p
        LEFT JOIN discord_users du
            ON du.discord_id = p.claimed_by_discord_id
        WHERE p.room_id = :room_id
          AND p.is_claimable = TRUE
          AND p.player_slotname IS NOT NULL
          AND BTRIM(p.player_slotname) <> ''
        GROUP BY
            p.player_slotname,
            p.claimed_by_discord_id,
            COALESCE(NULLIF(BTRIM(du.global_name), ''), du.username, p.claimed_by_discord_id)
        ORDER BY LOWER(p.player_slotname) ASC, p.player_slotname ASC
        """
    )
    with session_scope() as db_session:
        try:
            rows = db_session.execute(query, {"room_id": int(room_id)}).mappings().all()
        except Exception:
            if room_live_updates.strict_reads_enabled():
                raise
            logger.warning("Could not load claim slot entries for room_id=%s", room_id, exc_info=True)
            return []
    return [
        {
            "slotname": str(row["slotname"]),
            "claimed_by_discord_id": str(row.get("claimed_by_discord_id") or "").strip(),
            "claim_username": str(row.get("claim_username") or "").strip(),
        }
        for row in rows
    ]


def get_slot_filter_claims(viewer_id: str, room_id: int) -> tuple[set[str], list[dict]]:
    """Load Mine and the user list from the same room snapshot."""
    if not viewer_id:
        return set(), []
    entries = get_room_claim_slot_entries(room_id)
    mine = {entry["slotname"] for entry in entries if entry["claimed_by_discord_id"] == viewer_id}
    return mine, entries


def build_slot_filter_groups(entries: list[dict], viewer_id: str, finders: list[str]) -> list[dict]:
    """Expose only the display names and selectable slots for this view."""
    if not viewer_id or not entries:
        return []
    available = set(finders)
    slots: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    for entry in entries:
        slot = entry["slotname"]
        if slot not in available:
            continue
        owner = entry["claimed_by_discord_id"]
        slots.setdefault(owner, []).append(slot)
        name = entry["claim_username"]
        names[owner] = name if name and name != owner else "Unknown user"

    groups = []
    if "" in slots:
        groups.append({"name": None, "slots": slots.pop("")})
    counts = Counter(names[owner].casefold() for owner in slots)
    for owner in sorted(slots, key=lambda key: (key != viewer_id, names[key].casefold(), slots[key][0])):
        name = names[owner]
        if counts[name.casefold()] > 1 or name.casefold() in {"all", "unclaimed"}:
            name = f"{name} ({slots[owner][0]})"
        groups.append({"name": name, "slots": slots[owner]})
    return groups


def room_has_name(db_session, room_id: int) -> bool:
    query = text(
        """
        SELECT 1
        FROM tracked_rooms tl
        WHERE tl.id = :room_id
          AND tl.room_name IS NOT NULL
          AND BTRIM(tl.room_name) <> ''
        LIMIT 1
        """
    )
    row = db_session.execute(
        query,
        {"room_id": int(room_id)},
    ).first()
    return row is not None


def _is_user_admin_for_room(db_session, discord_user_id: str, room_id: int) -> bool:
    query = text(
        """
        SELECT 1
        FROM room_followers
        WHERE discord_user = :discord_user_id
          AND room_id = :room_id
          AND is_admin = TRUE
        LIMIT 1
        """
    )
    row = db_session.execute(
        query,
        {"discord_user_id": discord_user_id, "room_id": int(room_id)},
    ).first()
    return row is not None


def claim_slot_for_user(discord_user_id: str, room_id: int, slotname: str) -> tuple[bool, str]:
    discord_user_id_clean = (discord_user_id or "").strip()
    slotname_clean = (slotname or "").strip()
    if not discord_user_id_clean:
        return False, "Please log in."
    if int(room_id) < 1:
        return False, "Please select a room."
    if not slotname_clean:
        return False, "Please select a slot."

    with session_scope() as db_session:
        if not room_has_name(db_session, int(room_id)):
            return False, "Room cannot be claimed."

        slot_query = text(
            """
            SELECT player_slotname, claimed_by_discord_id
            FROM room_players
            WHERE room_id = :room_id
              AND is_claimable = TRUE
              AND (
                    player_slotname = :slotname
                 OR slot_alias = :slotname
              )
            ORDER BY CASE WHEN player_slotname = :slotname THEN 0 ELSE 1 END, id ASC
            LIMIT 1
            """
        )
        slot_row = db_session.execute(
            slot_query,
            {"room_id": int(room_id), "slotname": slotname_clean},
        ).mappings().first()
        if slot_row is None:
            return False, "Selected slot not found."

        canonical_slotname = str(slot_row.get("player_slotname") or "").strip()
        if not canonical_slotname:
            return False, "Selected slot not found."

        claimed_by_other_user = db_session.execute(
            text(
                """
                SELECT 1
                FROM room_players
                WHERE room_id = :room_id
                  AND player_slotname = :slotname
                  AND is_claimable = TRUE
                  AND claimed_by_discord_id IS NOT NULL
                  AND claimed_by_discord_id <> :discord_id
                LIMIT 1
                """
            ),
            {
                "room_id": int(room_id),
                "slotname": canonical_slotname,
                "discord_id": discord_user_id_clean,
            },
        ).first()
        if claimed_by_other_user is not None:
            return False, "This slot is already claimed."

        updated = db_session.execute(
            text(
                """
                UPDATE room_players
                SET claimed_by_discord_id = :discord_id
                WHERE room_id = :room_id
                  AND player_slotname = :slotname
                  AND is_claimable = TRUE
                  AND claimed_by_discord_id IS DISTINCT FROM :discord_id
                RETURNING 1
                """
            ),
            {
                "discord_id": discord_user_id_clean,
                "room_id": int(room_id),
                "slotname": canonical_slotname,
            },
        )
        changed = updated.first() is not None
        if not changed and slot_row.get("claimed_by_discord_id") != discord_user_id_clean:
            return False, "Selected slot not found."
        db_session.execute(
            text(
                """
                INSERT INTO room_followers (room_id, discord_user, is_admin)
                VALUES (:room_id, :discord_id, FALSE)
                ON CONFLICT (room_id, discord_user) DO NOTHING
                """
            ),
            {
                "room_id": int(room_id),
                "discord_id": discord_user_id_clean,
            },
        )
        if changed:
            room_live_updates.bump_room_view_revision(db_session, room_id)
    return True, "Slot claimed."


def delete_slot_claim_for_user(discord_user_id: str, room_id: int, slotname: str) -> bool:
    discord_user_id_clean = (discord_user_id or "").strip()
    slotname_clean = (slotname or "").strip()
    if not discord_user_id_clean or int(room_id) < 1 or not slotname_clean:
        return False

    with session_scope() as db_session:
        result = db_session.execute(
            text(
                """
                UPDATE room_players
                SET claimed_by_discord_id = NULL
                WHERE room_id = :room_id
                  AND player_slotname = :slotname
                  AND claimed_by_discord_id = :discord_id
                RETURNING 1
                """
            ),
            {
                "discord_id": discord_user_id_clean,
                "room_id": int(room_id),
                "slotname": slotname_clean,
            },
        )
        changed = result.first() is not None
        if changed:
            room_live_updates.bump_room_view_revision(db_session, room_id)
        return changed


def delete_all_slot_claims_for_user_room(discord_user_id: str, room_id: int) -> int:
    discord_user_id_clean = (discord_user_id or "").strip()
    if not discord_user_id_clean or int(room_id) < 1:
        return 0

    with session_scope() as db_session:
        result = db_session.execute(
            text(
                """
                UPDATE room_players
                SET claimed_by_discord_id = NULL
                WHERE room_id = :room_id
                  AND is_claimable = TRUE
                  AND claimed_by_discord_id = :discord_id
                RETURNING 1
                """
            ),
            {
                "discord_id": discord_user_id_clean,
                "room_id": int(room_id),
            },
        )
        changed_count = len(result.fetchall())
        if changed_count:
            room_live_updates.bump_room_view_revision(db_session, room_id)
        return changed_count


def delete_slot_claim_for_admin_room(
    admin_discord_user_id: str, room_id: int, claim_discord_id: str, slotname: str
) -> bool:
    admin_discord_user_id_clean = (admin_discord_user_id or "").strip()
    claim_discord_id_clean = (claim_discord_id or "").strip()
    slotname_clean = (slotname or "").strip()
    if not admin_discord_user_id_clean or int(room_id) < 1 or not claim_discord_id_clean or not slotname_clean:
        return False

    with session_scope() as db_session:
        if not _is_user_admin_for_room(db_session, admin_discord_user_id_clean, int(room_id)):
            return False

        result = db_session.execute(
            text(
                """
                UPDATE room_players
                SET claimed_by_discord_id = NULL
                WHERE room_id = :room_id
                  AND player_slotname = :slotname
                  AND claimed_by_discord_id = :claim_discord_id
                RETURNING 1
                """
            ),
            {
                "room_id": int(room_id),
                "claim_discord_id": claim_discord_id_clean,
                "slotname": slotname_clean,
            },
        )
        changed = result.first() is not None
        if changed:
            room_live_updates.bump_room_view_revision(db_session, room_id)
        return changed


def delete_all_slot_claims_for_admin_room(admin_discord_user_id: str, room_id: int, claim_discord_id: str) -> int:
    admin_discord_user_id_clean = (admin_discord_user_id or "").strip()
    claim_discord_id_clean = (claim_discord_id or "").strip()
    if not admin_discord_user_id_clean or int(room_id) < 1 or not claim_discord_id_clean:
        return 0

    with session_scope() as db_session:
        if not _is_user_admin_for_room(db_session, admin_discord_user_id_clean, int(room_id)):
            return 0

        result = db_session.execute(
            text(
                """
                UPDATE room_players
                SET claimed_by_discord_id = NULL
                WHERE room_id = :room_id
                  AND is_claimable = TRUE
                  AND claimed_by_discord_id = :claim_discord_id
                RETURNING 1
                """
            ),
            {"room_id": int(room_id), "claim_discord_id": claim_discord_id_clean},
        )
        changed_count = len(result.fetchall())
        if changed_count:
            room_live_updates.bump_room_view_revision(db_session, room_id)
        return changed_count
