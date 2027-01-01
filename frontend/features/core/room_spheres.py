"""Sphere state, summaries, auto limits and open slot counts."""

import logging
from typing import TypedDict

from sqlalchemy import text

from features.core import room_metadata
from database import room_tables
from database.db import session_scope


logger = logging.getLogger(__name__)

USER_SUMMARY_MODES = ("standard", "group_spheres", "hidden")


def normalize_user_summary_mode(value: object) -> str:
    mode = str(value or "standard").strip().lower()
    return mode if mode in USER_SUMMARY_MODES else "standard"


class RoomSphereState(TypedDict):
    current_sphere: int | None
    min_sphere: int | None
    max_sphere: int | None


def _build_sphere_summary(
    sphere_rows: list[dict[str, object]],
    progression_only: bool,
    include_checked_filler: bool,
    *,
    in_logic_only: bool = False,
    user_summary_mode: str = "standard",
    minimal_sphere_shown: int | None = None,
) -> dict[str, object]:
    total_field = "progression_total_checks" if progression_only else "total_checks"
    logic_open_field = "progression_in_logic_open_checks" if progression_only else "in_logic_open_checks"
    if progression_only:
        found_field = "progression_found_checks" if include_checked_filler else "progression_checked_checks"
    else:
        found_field = "found_checks" if include_checked_filler else "checked_checks"

    summary_rows: list[dict[str, int]] = []
    total_found = 0
    total_checks = 0
    for row in sphere_rows:
        sphere_value = int(row["sphere"])
        found_value = int(row.get(found_field) or 0)
        if in_logic_only:
            total_value = found_value + int(row[logic_open_field])
        else:
            total_value = int(row.get(total_field) or 0)
        if total_value <= 0:
            continue
        summary_rows.append(
            {
                "sphere": sphere_value,
                "found": found_value,
                "total": total_value,
            }
        )
        total_found += found_value
        total_checks += total_value

    if user_summary_mode == "hidden":
        return {"rows": [], "total_found": total_found, "total_checks": total_checks}
    if user_summary_mode == "group_spheres":
        current_sphere = _calculate_room_auto_sphere_max(
            sphere_rows, minimal_sphere_shown=minimal_sphere_shown,
        )
        grouped_rows = _group_user_summary_rows(summary_rows, current_sphere)
        return {"rows": grouped_rows, "total_found": total_found, "total_checks": total_checks}

    aggregated_rows: list[dict[str, object]] = []
    index = 0
    while index < len(summary_rows):
        current = summary_rows[index]
        current_sphere = int(current["sphere"])
        current_found = int(current["found"])
        current_total = int(current["total"])

        run_start = index
        run_end = index
        run_total_sum = current_total
        is_complete = current_total > 0 and current_found == current_total
        if is_complete:
            while run_end + 1 < len(summary_rows):
                next_row = summary_rows[run_end + 1]
                next_sphere = int(next_row["sphere"])
                next_found = int(next_row["found"])
                next_total = int(next_row["total"])
                if next_sphere != int(summary_rows[run_end]["sphere"]) + 1:
                    break
                if next_total <= 0 or next_found != next_total:
                    break
                run_end += 1
                run_total_sum += next_total

        run_length = run_end - run_start + 1
        if is_complete and run_length >= 2:
            first_sphere = int(summary_rows[run_start]["sphere"])
            last_sphere = int(summary_rows[run_end]["sphere"])
            aggregated_rows.append(
                {
                    "sphere": first_sphere,
                    "sphere_start": first_sphere,
                    "sphere_end": last_sphere,
                    "is_complete": True,
                    "is_grouped": True,
                    "sphere_label": f"Sphere {first_sphere}\n-\nSphere {last_sphere}",
                    "checks_left_display": "None",
                    "found_display": run_total_sum,
                    "total": run_total_sum,
                }
            )
            index = run_end + 1
            continue

        checks_left = max(current_total - current_found, 0)
        aggregated_rows.append(
            {
                "sphere": current_sphere,
                "sphere_start": current_sphere,
                "sphere_end": current_sphere,
                "is_complete": checks_left == 0,
                "is_grouped": False,
                "sphere_label": f"Sphere {current_sphere}",
                "checks_left_display": "None" if checks_left == 0 else checks_left,
                "found_display": current_found,
                "total": current_total,
            }
        )
        index += 1

    return {"rows": aggregated_rows, "total_found": total_found, "total_checks": total_checks}


def _group_user_summary_rows(
    summary_rows: list[dict[str, int]],
    current_sphere: int | None,
) -> list[dict[str, object]]:
    if current_sphere is None:
        return []
    groups = (
        [row for row in summary_rows if row["sphere"] <= current_sphere],
        [row for row in summary_rows if row["sphere"] > current_sphere],
    )
    result: list[dict[str, object]] = []
    for rows in groups:
        if not rows:
            continue
        first_sphere = rows[0]["sphere"]
        last_sphere = rows[-1]["sphere"]
        total = sum(row["total"] for row in rows)
        found = sum(row["found"] for row in rows)
        checks_left = max(total - found, 0)
        result.append(
            {
                "sphere": first_sphere,
                "sphere_start": first_sphere,
                "sphere_end": last_sphere,
                "is_complete": checks_left == 0,
                "is_grouped": True,
                "sphere_label": (
                    f"Sphere {first_sphere}\n-\nSphere {last_sphere}"
                    if first_sphere != last_sphere else f"Sphere {first_sphere}"
                ),
                "checks_left_display": checks_left if checks_left else "None",
                "found_display": found,
                "total": total,
            }
        )
    return result


def get_sphere_summary(
    room_id: int,
    progression_only: bool,
    include_checked_filler: bool = False,
    *,
    sphere_rows: list[dict[str, object]] | None = None,
    in_logic_only: bool = False,
    user_summary_mode: str = "standard",
    minimal_sphere_shown: int | None = None,
) -> dict[str, object]:
    if int(room_id) < 1:
        return {"rows": [], "total_found": 0, "total_checks": 0}

    metadata_rows = sphere_rows
    if metadata_rows is None:
        metadata = room_metadata.get_room_view_metadata(
            room_id,
            filter_mode="open",
            include_receivers=False,
            include_filter_options=False,
            include_summary_logic=in_logic_only,
        )
        metadata_rows = metadata["sphere_rows"]

    return _build_sphere_summary(
        metadata_rows,
        progression_only=progression_only,
        include_checked_filler=include_checked_filler,
        in_logic_only=in_logic_only,
        user_summary_mode=normalize_user_summary_mode(user_summary_mode),
        minimal_sphere_shown=minimal_sphere_shown,
    )


def get_open_slot_counts_for_sphere(
    room_id: int,
    sphere: int,
    progression_only: bool = False,
    in_logic_only: bool = False,
) -> list[dict[str, object]]:
    if int(room_id) < 1 or int(sphere) < 1:
        return []

    where_parts = [
        "masterdata.room_id = :room_id",
        "masterdata.sphere = :sphere",
        "masterdata.check_status = 'Open'",
    ]
    if progression_only:
        where_parts.append("(masterdata.progression & 1) <> 0")
    source = room_tables.master_table_name(room_id)
    if in_logic_only:
        source = "room_items_logic"
        where_parts.append("masterdata.in_logic")
    where_clause = " AND ".join(where_parts)

    query = text(
        f"""
        SELECT
            finder.player_slotname AS finder,
            COUNT(*) AS open_checks
        FROM "{source}" masterdata
        JOIN room_players finder ON finder.id = masterdata.finder_player_id
        WHERE {where_clause}
        GROUP BY finder.player_slotname
        ORDER BY open_checks DESC, finder.player_slotname ASC
        """
    )

    with session_scope() as db_session:
        try:
            rows = db_session.execute(query, {"room_id": int(room_id), "sphere": int(sphere)}).mappings().all()
        except Exception:
            logger.warning(
                "Could not load open slot counts for room_id=%s sphere=%s",
                room_id,
                sphere,
                exc_info=True,
            )
            return []

    return [
        {
            "slot": str(row["finder"] or ""),
            "open_checks": int(row["open_checks"] or 0),
        }
        for row in rows
        if int(row["open_checks"] or 0) > 0
    ]


def get_room_auto_sphere_max(
    room_id: int,
    minimal_sphere_shown: int | None = None,
    *,
    sphere_rows: list[dict[str, object]] | None = None,
) -> int | None:
    if int(room_id) < 1:
        return None

    metadata_rows = sphere_rows
    if metadata_rows is None:
        metadata = room_metadata.get_room_view_metadata(
            room_id,
            filter_mode="open",
            include_receivers=False,
            include_filter_options=False,
        )
        metadata_rows = metadata["sphere_rows"]

    return _calculate_room_auto_sphere_max(
        metadata_rows,
        minimal_sphere_shown=minimal_sphere_shown,
    )


def _calculate_room_auto_sphere_max(
    sphere_rows: list[dict[str, object]],
    *,
    minimal_sphere_shown: int | None,
) -> int | None:

    if not sphere_rows:
        return None
    # Only Open holds back Current Sphere; other statuses belong to other views.
    max_sphere = int(sphere_rows[-1]["sphere"])
    current_sphere = next(
        (
            int(row["sphere"]) for row in sphere_rows
            if int(row.get("open_checks", max(
                0, int(row.get("total_checks") or 0) - int(row.get("found_checks") or 0),
            )) or 0) > 0
        ),
        max_sphere,
    )
    if minimal_sphere_shown is not None:
        current_sphere = max(current_sphere, int(minimal_sphere_shown))
    return min(current_sphere, max_sphere)


def _empty_room_sphere_state() -> RoomSphereState:
    return {"current_sphere": None, "min_sphere": None, "max_sphere": None}


def get_room_sphere_state(room_id: int, *, include_marked_fillers: bool = False) -> RoomSphereState:
    room_id_value = int(room_id)
    if room_id_value < 1:
        return _empty_room_sphere_state()

    open_predicate = (
        "check_status IN ('Open', 'Filler', 'Bugged')"
        if include_marked_fillers else "check_status = 'Open'"
    )
    current_sphere_expression = f"MIN(sphere) FILTER (WHERE {open_predicate})"
    if not include_marked_fillers:
        current_sphere_expression = f"COALESCE({current_sphere_expression}, MAX(sphere))"

    query = text(
        f"""
        SELECT
            {current_sphere_expression} AS current_sphere,
            MIN(sphere) AS min_sphere,
            MAX(sphere) AS max_sphere
        FROM "{room_tables.master_table_name(room_id_value)}"
        WHERE room_id = :room_id
        """
    )
    try:
        with session_scope() as db_session:
            row = db_session.execute(query, {"room_id": room_id_value}).mappings().first()
    except Exception:
        logger.warning("Could not load sphere state for room_id=%s", room_id_value, exc_info=True)
        return _empty_room_sphere_state()

    if not row:
        return _empty_room_sphere_state()
    return {
        "current_sphere": int(row["current_sphere"]) if row.get("current_sphere") is not None else None,
        "min_sphere": int(row["min_sphere"]) if row.get("min_sphere") is not None else None,
        "max_sphere": int(row["max_sphere"]) if row.get("max_sphere") is not None else None,
    }


def get_release_sphere_for_room(room_id: int) -> int | None:
    return get_room_sphere_state(room_id, include_marked_fillers=True)["current_sphere"]
