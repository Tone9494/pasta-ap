"""Roundup statistics and sorted slot and claim lists."""

import logging
from typing import TypedDict

from sqlalchemy import text

from database import room_tables
from database.db import session_scope
from features.core import room_filters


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

    sphere_min_value = room_filters.parse_sphere_filter(sphere_min_raw)
    if sphere_min_value is None:
        sphere_min_value = 1
    sphere_min_value = max(sphere_min_limit_low, min(sphere_min_value, sphere_min_limit_high))

    sphere_max_value = room_filters.parse_sphere_filter(sphere_max_raw)
    if sphere_max_value is None:
        sphere_max_value = default_sphere_value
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
    sphere_logic: str = "disabled",
    sort_by: str = "discord_name",
) -> str:
    found_checks = roundup_data["found_checks"]
    total_checks = roundup_data["total_checks"]
    unfound_checks = roundup_data["unfound_checks"]
    open_slots_count = roundup_data["open_slots_count"]
    found_percentage_hundredths = 0 if total_checks <= 0 else (found_checks * 10_000) // total_checks
    found_percentage_text = (
        f"{found_percentage_hundredths // 100}.{found_percentage_hundredths % 100:02d}"
    )
    if sphere_logic == "all_spheres":
        scope = "all spheres"
    elif sphere_min_value == sphere_max_value:
        scope = f"Sphere {sphere_min_value}"
    else:
        scope = f"Spheres {sphere_min_value} to {sphere_max_value}"
    slot_scope = "all spheres" if sphere_logic == "all_spheres" else "selected spheres"
    summary = (
        f"Checks done in {scope}: {found_checks}/{total_checks} ({found_percentage_text}%)\n\n"
        f"Number of missing checks in {scope}: {unfound_checks} checks in {open_slots_count} slots\n\n"
    )
    if sphere_logic in {"selected_range", "all_spheres"}:
        summary = f"Sphere Logic applies only to missing checks.\n\n{summary}"
    counts = roundup_data.get("open_check_counts") or {}
    by_checks = sort_by == "open_checks"

    def slot_count(slotname: str) -> int:
        return counts.get(slotname, 0)

    def with_count(label: str, count: int) -> str:
        return f"{label} ({count})" if show_slot_check_counts else label

    def slot_labels(names: list[str]) -> list[str]:
        if by_checks:
            names = sorted(names, key=slot_count, reverse=True)
        return [with_count(name, slot_count(name)) for name in names]

    # Stable sorts keep the reader's alphabetical order for equal counts.
    if ping_format not in {"per_slot", "per_slot_grouped"}:
        slotname_list_text = ", ".join(slot_labels(roundup_data["open_slotnames"])) or "None"
        summary += f"Unique Slotnames in the list for these spheres: {slotname_list_text}"
        if ping_format != "grouped":
            return summary

    claimed_rows = roundup_data["claimed_rows"]
    # Keep the count and sort name independent of the copyable text.
    slot_lines: list[tuple[int, str, str]] = []
    if ping_format == "per_slot":
        for row in claimed_rows:
            name = row["slotname"]
            count = slot_count(name)
            display_name = row.get("display_name") or row["discord_id"]
            slot_lines.append((count, display_name, f"{with_count(name, count)} <@{row['discord_id']}>"))
    else:
        slotnames_by_user: dict[str, list[str]] = {}
        display_names: dict[str, str] = {}
        for row in claimed_rows:
            user_id = row["discord_id"]
            slotnames_by_user.setdefault(user_id, []).append(row["slotname"])
            display_names[user_id] = row.get("display_name") or user_id
        user_counts = {
            discord_id: sum(slot_count(name) for name in names)
            for discord_id, names in slotnames_by_user.items()
        }
        if ping_format == "grouped":
            user_ids = roundup_data["ping_user_ids"]
            if by_checks:
                user_ids = sorted(user_ids, key=lambda user_id: user_counts.get(user_id, 0), reverse=True)
            pings = [f"<@{user_id}>" for user_id in user_ids]
            unclaimed_labels = slot_labels(roundup_data["unclaimed_slotnames"])
            if pings:
                summary += f"\n\nPlayers with checks left in {slot_scope}: {', '.join(pings)}"
            if unclaimed_labels:
                summary += f"\n\nUnclaimed Slots with checks left in {slot_scope}: {', '.join(unclaimed_labels)}"
            return summary
        for user_id, slotnames in slotnames_by_user.items():
            if by_checks:
                slotnames.sort(key=slot_count, reverse=True)
            names = ", ".join(slotnames)
            count = user_counts[user_id]
            slot_lines.append((count, display_names[user_id], f"{with_count(names, count)} <@{user_id}>"))

    for name in roundup_data["unclaimed_slotnames"]:
        count = slot_count(name)
        slot_lines.append((count, name, with_count(name, count)))
    if by_checks:
        slot_lines.sort(key=lambda line: (-line[0], line[1].casefold(), line[1]))
    slot_block = "\n".join(line for _, _, line in slot_lines) or "None"
    return summary + f"Unique slots with checks left in {slot_scope}:\n{slot_block}"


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


def get_roundup_data(
    room_id: int, sphere_min: int, sphere_max: int, *, sphere_logic: str = "disabled",
) -> RoundupData:
    room_id_value = int(room_id)
    if room_id_value < 1:
        return _empty_roundup_data()

    sphere_min_value = int(sphere_min)
    sphere_max_value = int(sphere_max)
    if sphere_max_value < sphere_min_value:
        sphere_min_value, sphere_max_value = sphere_max_value, sphere_min_value

    source = room_tables.master_table_name(room_id_value)
    conditions = ["room_id = :room_id"]
    params = {"room_id": room_id_value}
    if sphere_logic != "all_spheres":
        conditions.append("sphere BETWEEN :sphere_min AND :sphere_max")
        params.update(sphere_min=sphere_min_value, sphere_max=sphere_max_value)
    found = "check_status IN ('Filler', 'Bugged', 'Release', 'Checked')"
    if sphere_logic in {"selected_range", "all_spheres"}:
        source = "room_items_logic"
        conditions.append(f"({found} OR (check_status = 'Open' AND in_logic))")

    query = text(
        f"""
        WITH filtered_items AS MATERIALIZED (
            SELECT check_status, finder_player_id
            FROM "{source}"
            WHERE {" AND ".join(conditions)}
        ),
        stats AS (
            SELECT
                COUNT(*) AS total_checks,
                COUNT(*) FILTER (WHERE {found}) AS found_checks,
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
            rows = db_session.execute(query, params).mappings().all()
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
