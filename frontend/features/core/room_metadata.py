"""Shared sphere metadata and filter options for room views."""

import logging

from sqlalchemy import text

from features.core import room_live_updates
from features.core.room_filters import PROGRESSION_FILTER_ORDER
from database import room_tables
from database.db import session_scope


logger = logging.getLogger(__name__)


_ROOM_METADATA_FILTER_PREDICATES = {
    "open": "check_status = 'Open'",
    "marked": "check_status IN ('Filler', 'Bugged')",
    "checked": "check_status IN ('Checked', 'Release')",
}


def _empty_room_view_metadata() -> dict[str, object]:
    return {
        "sphere_rows": [],
        "slot_order": [],
        "filter_options": {
            "spheres": [],
            "progressions": [],
            "finders": [],
        },
    }


def _normalize_room_sphere_metadata_rows(rows) -> list[dict[str, object]]:
    normalized_rows: list[dict[str, object]] = []
    numeric_fields = (
        "total_checks",
        "checked_checks",
        "found_checks",
        "open_checks",
        "marked_checks",
        "progression_total_checks",
        "progression_checked_checks",
        "progression_found_checks",
        "progression_open_checks",
        "progression_marked_checks",
        "filter_match_checks",
    )
    for row in rows:
        normalized_row: dict[str, object] = {"sphere": int(row["sphere"])}
        for field_name in numeric_fields:
            normalized_row[field_name] = int(row.get(field_name) or 0)
        normalized_row["filter_finder_ids"] = [int(value) for value in (row.get("filter_finder_ids") or [])]
        normalized_row["filter_receiver_ids"] = [int(value) for value in (row.get("filter_receiver_ids") or [])]
        normalized_rows.append(normalized_row)
    return normalized_rows


def _build_room_filter_options(
    sphere_rows: list[dict[str, object]],
    player_names: list[str],
    *,
    filter_spheres_all: bool,
) -> dict[str, list]:
    spheres = [
        int(row["sphere"])
        for row in sphere_rows
        if filter_spheres_all or int(row.get("filter_match_checks") or 0) > 0
    ]
    finders = sorted(
        {str(value) for value in player_names if str(value).strip()},
        key=lambda value: (value.casefold(), value),
    )
    return {
        "spheres": spheres,
        "progressions": list(PROGRESSION_FILTER_ORDER),
        "finders": finders,
    }


def _build_room_metadata_query(
    room_id: int,
    filter_predicate: str,
    *,
    include_receivers: bool,
    include_filter_options: bool,
    include_logic: bool = False,
    include_summary_logic: bool = False,
) -> str:
    table_name = room_tables.master_table_name(room_id)
    count_conditions = (
        ("checked_checks", "check_status IN ('Checked', 'Release')"),
        ("found_checks", "check_status IN ('Filler', 'Bugged', 'Release', 'Checked')"),
        ("open_checks", "check_status = 'Open'"),
        ("marked_checks", "check_status IN ('Filler', 'Bugged')"),
        ("progression_total_checks", "is_progression"),
        ("progression_checked_checks", "is_progression AND check_status IN ('Checked', 'Release')"),
        ("progression_found_checks", "is_progression AND check_status IN ('Filler', 'Bugged', 'Release', 'Checked')"),
        ("progression_open_checks", "is_progression AND check_status = 'Open'"),
        ("progression_marked_checks", "is_progression AND check_status IN ('Filler', 'Bugged')"),
    )
    count_source = "room_items_logic" if include_summary_logic else table_name
    logic_group = ", in_logic" if include_summary_logic else ""
    if include_summary_logic:
        count_conditions += (
            ("in_logic_open_checks", "check_status = 'Open' AND in_logic"),
            ("progression_in_logic_open_checks", "is_progression AND check_status = 'Open' AND in_logic"),
        )
    count_columns = [
        "sphere",
        "SUM(check_count)::BIGINT AS total_checks",
        *(
            f"COALESCE(SUM(check_count) FILTER (WHERE {condition}), 0)::BIGINT AS {name}"
            for name, condition in count_conditions
        ),
        (
            f"COALESCE(SUM(check_count) FILTER (WHERE {filter_predicate}), 0)::BIGINT AS filter_match_checks"
            if include_filter_options
            else "0::BIGINT AS filter_match_checks"
        ),
    ]
    counts_sql = ",\n                ".join(count_columns)
    common_tables = [
        f"""
        grouped_counts AS (
            SELECT sphere, check_status, (progression & 1) <> 0 AS is_progression{logic_group},
                   COUNT(*) AS check_count
            FROM "{count_source}"
            WHERE room_id = :room_id
            GROUP BY sphere, check_status, (progression & 1) <> 0{logic_group}
        )
        """,
        f"""
        sphere_counts AS (
            SELECT
                {counts_sql}
            FROM grouped_counts
            GROUP BY sphere
        )
        """,
    ]
    result_columns = [
        "counts.sphere",
        "counts.total_checks",
        *(f"counts.{name}" for name, _condition in count_conditions),
        "counts.filter_match_checks",
    ]
    joins = []
    if include_logic:
        result_columns.append("finder_ids.has_in_logic")
    for role in ("finder", "receiver"):
        if include_filter_options and (role == "finder" or include_receivers):
            with_logic = include_logic and role == "finder"
            source = "room_items_logic" if with_logic else table_name
            logic_column = ", in_logic" if with_logic else ""
            logic_summary = ", BOOL_OR(in_logic) AS has_in_logic" if with_logic else ""
            common_tables.append(
                f"""
                {role}_ids AS (
                    SELECT sphere, ARRAY_AGG(player_id ORDER BY player_id) AS player_ids{logic_summary}
                    FROM (
                        SELECT DISTINCT sphere, {role}_player_id AS player_id{logic_column}
                        FROM "{source}"
                        WHERE room_id = :room_id AND {filter_predicate}
                    ) matching_players
                    GROUP BY sphere
                )
                """
            )
            result_columns.append(
                f"COALESCE({role}_ids.player_ids, ARRAY[]::BIGINT[]) AS filter_{role}_ids"
            )
            joins.append(f"LEFT JOIN {role}_ids ON {role}_ids.sphere = counts.sphere")
        else:
            result_columns.append(f"ARRAY[]::BIGINT[] AS filter_{role}_ids")

    common_tables_sql = ",\n".join(common_tables)
    result_columns_sql = ",\n            ".join(result_columns)
    joins_sql = "\n        ".join(joins)
    return f"""
        WITH {common_tables_sql}
        SELECT
            {result_columns_sql}
        FROM sphere_counts counts
        {joins_sql}
        ORDER BY counts.sphere ASC
        """


def get_room_view_metadata(
    room_id: int,
    *,
    filter_mode: str,
    include_receivers: bool,
    filter_spheres_all: bool = False,
    include_filter_options: bool = True,
    include_logic: bool = False,
    include_summary_logic: bool = False,
) -> dict[str, object]:
    room_id_value = int(room_id)
    if room_id_value < 1:
        return _empty_room_view_metadata()

    filter_predicate = _ROOM_METADATA_FILTER_PREDICATES.get(str(filter_mode or "").strip().lower())
    if filter_predicate is None:
        raise ValueError(f"Unsupported room metadata filter mode: {filter_mode}")

    include_logic = include_logic and filter_mode == "open" and include_filter_options
    query = text(
        _build_room_metadata_query(
            room_id_value,
            filter_predicate,
            include_receivers=include_receivers,
            include_filter_options=include_filter_options,
            include_logic=include_logic,
            include_summary_logic=include_summary_logic,
        )
    )

    try:
        with session_scope() as db_session:
            raw_rows = db_session.execute(query, {"room_id": room_id_value}).mappings().all()
    except Exception:
        if room_live_updates.strict_reads_enabled():
            raise
        logger.warning("Could not load room sphere metadata for room_id=%s", room_id_value, exc_info=True)
        return _empty_room_view_metadata()

    sphere_rows = _normalize_room_sphere_metadata_rows(raw_rows)
    if include_summary_logic:
        for row, raw in zip(sphere_rows, raw_rows):
            row["in_logic_open_checks"] = int(raw["in_logic_open_checks"])
            row["progression_in_logic_open_checks"] = int(raw["progression_in_logic_open_checks"])
    if include_logic:
        for row, raw in zip(sphere_rows, raw_rows):
            row["has_in_logic"] = bool(raw.get("has_in_logic"))
    player_ids: set[int] = set()
    if include_filter_options:
        for row in sphere_rows:
            player_ids.update(int(value) for value in (row.get("filter_finder_ids") or []))
            player_ids.update(int(value) for value in (row.get("filter_receiver_ids") or []))

    player_names: list[str] = []
    slot_order: list[str] = []
    if include_filter_options and sphere_rows:
        try:
            with session_scope() as db_session:
                player_rows = db_session.execute(
                    text(
                        """
                        SELECT player_slotname, BOOL_OR(id = ANY(:player_ids)) AS available
                        FROM room_players
                        WHERE room_id = :room_id
                          AND BTRIM(player_slotname) <> ''
                        GROUP BY player_slotname
                        """
                    ),
                    {
                        "room_id": room_id_value,
                        "player_ids": sorted(player_ids),
                    },
                ).mappings().all()
            # Bit positions cover the entire room, even when this view has no matching checks.
            slot_order = sorted(
                {row["player_slotname"].strip() for row in player_rows if row["player_slotname"].strip()},
                key=lambda name: (name.casefold(), name),
            )
            player_names = [row["player_slotname"] for row in player_rows if row["available"]]
        except Exception:
            if room_live_updates.strict_reads_enabled():
                raise
            logger.warning("Could not resolve room metadata players for room_id=%s", room_id_value, exc_info=True)

    return {
        "sphere_rows": sphere_rows,
        "slot_order": slot_order,
        "filter_options": (
            _build_room_filter_options(
                sphere_rows,
                player_names,
                filter_spheres_all=filter_spheres_all,
            )
            if include_filter_options
            else _empty_room_view_metadata()["filter_options"]
        ),
    }
