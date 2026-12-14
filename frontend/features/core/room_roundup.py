"""Roundup statistics and sorted slot and claim lists."""

import logging
from typing import TypedDict

from sqlalchemy import text

from database import room_tables
from database.db import session_scope


logger = logging.getLogger(__name__)


class RoundupNoPingStats(TypedDict):
    found_checks: int
    total_checks: int
    unfound_checks: int
    open_slots_count: int
    open_slotnames: list[str]


class RoundupData(RoundupNoPingStats):
    open_check_counts: dict[str, int]
    ping_user_ids: list[str]
    claimed_rows: list[dict[str, str]]
    unclaimed_slotnames: list[str]


def resolve_roundup_sphere_range(
    sphere_state: dict,
    sphere_min_raw: str,
    sphere_max_raw: str,
) -> dict:
    current_sphere = sphere_state.get("current_sphere")
    current_sphere_text = str(current_sphere) if current_sphere is not None else "No open checks"
    room_min_sphere = sphere_state.get("min_sphere")
    room_max_sphere = sphere_state.get("max_sphere")

    default_sphere_value = current_sphere
    if default_sphere_value is None:
        default_sphere_value = room_min_sphere if room_min_sphere is not None else 1

    sphere_min_limit_low = room_min_sphere if room_min_sphere is not None else 1
    sphere_min_limit_high = current_sphere if current_sphere is not None else default_sphere_value
    if sphere_min_limit_high < sphere_min_limit_low:
        sphere_min_limit_high = sphere_min_limit_low

    sphere_max_limit_low = current_sphere if current_sphere is not None else default_sphere_value
    sphere_max_limit_high = room_max_sphere if room_max_sphere is not None else sphere_max_limit_low
    if sphere_max_limit_high < sphere_max_limit_low:
        sphere_max_limit_high = sphere_max_limit_low

    sphere_min_value = 1
    if sphere_min_raw.isdigit():
        sphere_min_value = int(sphere_min_raw)
    sphere_min_value = max(sphere_min_limit_low, min(sphere_min_value, sphere_min_limit_high))

    sphere_max_value = default_sphere_value
    if sphere_max_raw.isdigit():
        sphere_max_value = int(sphere_max_raw)
    sphere_max_value = max(sphere_max_limit_low, min(sphere_max_value, sphere_max_limit_high))

    return {
        "current_sphere_text": current_sphere_text,
        "sphere_min_value": sphere_min_value,
        "sphere_max_value": sphere_max_value,
        "sphere_min_limit_low": sphere_min_limit_low,
        "sphere_min_limit_high": sphere_min_limit_high,
        "sphere_max_limit_low": sphere_max_limit_low,
        "sphere_max_limit_high": sphere_max_limit_high,
    }


def format_roundup_text(
    roundup_data: RoundupData,
    sphere_min_value: int,
    sphere_max_value: int,
    *,
    ping_format: str,
    show_slot_check_counts: bool,
) -> str:
    found_checks = roundup_data["found_checks"]
    total_checks = roundup_data["total_checks"]
    unfound_checks = roundup_data["unfound_checks"]
    open_slots_count = roundup_data["open_slots_count"]
    open_slotnames = roundup_data["open_slotnames"]
    found_percentage_hundredths = 0 if total_checks <= 0 else (found_checks * 10_000) // total_checks
    found_percentage_text = (
        f"{found_percentage_hundredths // 100}.{found_percentage_hundredths % 100:02d}"
    )
    slotname_list_text = ", ".join(open_slotnames) if open_slotnames else "None"
    if sphere_min_value == sphere_max_value:
        checks_done_prefix = f"Checks done in Sphere {sphere_min_value}: "
        missing_checks_prefix = f"Number of missing checks in Sphere {sphere_min_value}: "
    else:
        checks_done_prefix = f"Checks done in Spheres {sphere_min_value} to {sphere_max_value}: "
        missing_checks_prefix = f"Number of missing checks in Spheres {sphere_min_value} to {sphere_max_value}: "
    roundup_output_text = (
        f"{checks_done_prefix}{found_checks}/{total_checks} ({found_percentage_text}%)\n\n"
        f"{missing_checks_prefix}{unfound_checks} checks in {open_slots_count} slots\n\n"
        f"Unique Slotnames in the list for these spheres: {slotname_list_text}"
    )
    if ping_format == "grouped":
        ping_user_ids = [str(value) for value in (roundup_data.get("ping_user_ids") or [])]
        unclaimed_slotnames = [str(value) for value in (roundup_data.get("unclaimed_slotnames") or [])]
        if ping_user_ids:
            ping_list_text = ", ".join(f"<@{discord_id}>" for discord_id in ping_user_ids)
            roundup_output_text += (
                f"\n\nPlayers with checks left in selected spheres: {ping_list_text}"
            )
        if unclaimed_slotnames:
            roundup_output_text += (
                f"\n\nUnclaimed Slots with checks left in selected spheres: {', '.join(unclaimed_slotnames)}"
            )
    elif ping_format in {"per_slot", "per_slot_grouped"}:
        open_check_counts = roundup_data.get("open_check_counts") or {}
        claimed_rows = list(roundup_data.get("claimed_rows") or [])
        unclaimed_slotnames = [str(value) for value in (roundup_data.get("unclaimed_slotnames") or [])]
        slot_lines: list[str] = []
        slotnames_by_user: dict[str, list[str]] = {}
        for row in claimed_rows:
            slotname = str(row.get("slotname") or "").strip()
            discord_id = str(row.get("discord_id") or "").strip()
            if not slotname or not discord_id:
                continue
            if ping_format == "per_slot_grouped":
                slotnames_by_user.setdefault(discord_id, []).append(slotname)
            else:
                count_text = f"({open_check_counts.get(slotname, 0)}) " if show_slot_check_counts else ""
                slot_lines.append(f"{slotname}, {count_text}<@{discord_id}>")
        for discord_id, slotnames in slotnames_by_user.items():
            open_checks = sum(open_check_counts.get(slotname, 0) for slotname in slotnames)
            count_text = f"({open_checks}) " if show_slot_check_counts else ""
            slot_lines.append(f"{', '.join(slotnames)}, {count_text}<@{discord_id}>")
        slot_lines.extend(
            f"{slotname}, ({open_check_counts.get(slotname, 0)})" if show_slot_check_counts else slotname
            for slotname in unclaimed_slotnames
        )
        slot_block = "\n".join(slot_lines) if slot_lines else "None"
        roundup_output_text = (
            f"{checks_done_prefix}{found_checks}/{total_checks} ({found_percentage_text}%)\n\n"
            f"{missing_checks_prefix}{unfound_checks} checks in {open_slots_count} slots\n\n"
            f"Unique slots with checks left in selected spheres:\n{slot_block}"
        )

    return roundup_output_text


def _empty_roundup_data() -> RoundupData:
    return {
        "found_checks": 0,
        "total_checks": 0,
        "unfound_checks": 0,
        "open_slots_count": 0,
        "open_slotnames": [],
        "open_check_counts": {},
        "ping_user_ids": [],
        "claimed_rows": [],
        "unclaimed_slotnames": [],
    }


def get_roundup_data(room_id: int, sphere_min: int, sphere_max: int) -> RoundupData:
    room_id_value = int(room_id)
    if room_id_value < 1:
        return _empty_roundup_data()

    sphere_min_value = int(sphere_min)
    sphere_max_value = int(sphere_max)
    if sphere_max_value < sphere_min_value:
        sphere_min_value, sphere_max_value = sphere_max_value, sphere_min_value

    query = text(
        f"""
        WITH filtered_items AS MATERIALIZED (
            SELECT check_status, finder_player_id
            FROM "{room_tables.master_table_name(room_id_value)}"
            WHERE room_id = :room_id AND sphere >= :sphere_min
              AND sphere <= :sphere_max
        ),
        stats AS (
            SELECT
                COUNT(*) AS total_checks,
                COUNT(*) FILTER (WHERE check_status IN ('Filler', 'Bugged', 'Release', 'Checked')) AS found_checks,
                COUNT(*) FILTER (WHERE check_status = 'Open') AS unfound_checks
            FROM filtered_items
        ),
        open_finders AS (
            SELECT finder_player_id, COUNT(*) AS open_checks
            FROM filtered_items
            WHERE check_status = 'Open'
            GROUP BY finder_player_id
        )
        SELECT
            stats.total_checks,
            stats.found_checks,
            stats.unfound_checks,
            open_finders.finder_player_id,
            open_finders.open_checks,
            finder.player_slotname AS slotname,
            claimed_player.claimed_by_discord_id AS discord_id,
            COALESCE(
                NULLIF(BTRIM(discord_user.global_name), ''),
                discord_user.username,
                claimed_player.claimed_by_discord_id
            ) AS display_name
        FROM stats
        LEFT JOIN open_finders ON TRUE
        LEFT JOIN room_players finder
            ON finder.room_id = :room_id
           AND finder.id = open_finders.finder_player_id
        LEFT JOIN room_players claimed_player
            ON claimed_player.room_id = :room_id
           AND claimed_player.player_slotname = finder.player_slotname
           AND claimed_player.is_claimable = TRUE
           AND claimed_player.claimed_by_discord_id IS NOT NULL
        LEFT JOIN discord_users discord_user
            ON discord_user.discord_id = claimed_player.claimed_by_discord_id
        """
    )

    try:
        with session_scope() as db_session:
            rows = db_session.execute(
                query,
                {
                    "room_id": room_id_value,
                    "sphere_min": sphere_min_value,
                    "sphere_max": sphere_max_value,
                },
            ).mappings().all()
    except Exception:
        logger.warning("Could not load roundup data for room_id=%s", room_id_value, exc_info=True)
        return _empty_roundup_data()

    if not rows:
        return _empty_roundup_data()

    first_row = rows[0]
    slot_to_users: dict[str, dict[str, str]] = {}
    slot_counts_by_finder: dict[str, dict[int, int]] = {}
    for row in rows:
        slotname = str(row.get("slotname") or "").strip()
        if not slotname:
            continue
        users_for_slot = slot_to_users.setdefault(slotname, {})
        finder_player_id = row.get("finder_player_id")
        if finder_player_id is not None:
            slot_counts_by_finder.setdefault(slotname, {})[int(finder_player_id)] = int(row.get("open_checks") or 0)
        discord_id = str(row.get("discord_id") or "").strip()
        if discord_id:
            display_name = str(row.get("display_name") or "").strip()
            users_for_slot[discord_id] = display_name or discord_id

    open_slotnames = sorted(slot_to_users, key=lambda value: (value.casefold(), value))
    ping_user_index: dict[str, str] = {}
    claimed_rows_by_key: dict[tuple[str, str], dict[str, str]] = {}
    unclaimed_slotnames: list[str] = []
    for slotname in open_slotnames:
        users_for_slot = slot_to_users[slotname]
        if not users_for_slot:
            unclaimed_slotnames.append(slotname)
            continue
        for discord_id, display_name in users_for_slot.items():
            ping_user_index[discord_id] = display_name
            claimed_rows_by_key[(slotname, discord_id)] = {
                "slotname": slotname,
                "discord_id": discord_id,
                "display_name": display_name,
            }

    ping_user_ids = [
        discord_id
        for discord_id, _display_name in sorted(
            ping_user_index.items(),
            key=lambda item: (item[1].casefold(), item[1], item[0].casefold(), item[0]),
        )
    ]
    claimed_rows = sorted(
        claimed_rows_by_key.values(),
        key=lambda value: (
            value["display_name"].casefold(),
            value["display_name"],
            value["slotname"].casefold(),
            value["slotname"],
            value["discord_id"].casefold(),
            value["discord_id"],
        ),
    )
    return {
        "found_checks": int(first_row.get("found_checks") or 0),
        "total_checks": int(first_row.get("total_checks") or 0),
        "unfound_checks": int(first_row.get("unfound_checks") or 0),
        "open_slots_count": len(open_slotnames),
        "open_slotnames": open_slotnames,
        "open_check_counts": {
            slotname: sum(slot_counts_by_finder.get(slotname, {}).values())
            for slotname in open_slotnames
        },
        "ping_user_ids": ping_user_ids,
        "claimed_rows": claimed_rows,
        "unclaimed_slotnames": unclaimed_slotnames,
    }
