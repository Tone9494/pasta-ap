"""Visible room rows, query filters, ordering and row formatting."""

import logging

from sqlalchemy import text

from features.core import room_filters, room_live_updates
from database import room_tables
from database.db import session_scope


logger = logging.getLogger(__name__)


def _sort_column_expression(column: str) -> str:
    if column in {"finder", "receiver", "item", "location", "game"}:
        return f"LOWER({column})"
    return column


def _progression_labels_from_mask(mask_value: int) -> str:
    labels: list[str] = []
    if int(mask_value) == 0:
        return room_filters.PROGRESSION_FILTER_LABELS["normal"]
    if int(mask_value) & 1:
        labels.append(room_filters.PROGRESSION_FILTER_LABELS["progression"])
    if int(mask_value) & 2:
        labels.append(room_filters.PROGRESSION_FILTER_LABELS["useful"])
    if int(mask_value) & 4:
        labels.append(room_filters.PROGRESSION_FILTER_LABELS["trap"])
    return ", ".join(labels) if labels else room_filters.PROGRESSION_FILTER_LABELS["normal"]


def _parse_sphere_bounds(raw_min: str, raw_max: str) -> tuple[int | None, int | None] | None:
    try:
        minimum = room_filters.parse_sphere_filter(raw_min)
        maximum = room_filters.parse_sphere_filter(raw_max)
    except ValueError:
        return None
    if minimum is not None and maximum is not None and minimum > maximum:
        return None
    return minimum, maximum


def _build_row_filter_clause(
    sphere_bounds: tuple[int | None, int | None],
    progression_values: list[str],
    filter_finders: list[str],
    slot_match: str,
    *,
    use_player_ids: bool = False,
) -> tuple[str, dict[str, str | int]]:
    conditions: list[str] = []
    params: dict[str, str | int] = {}
    minimum, maximum = sphere_bounds
    if minimum is not None:
        conditions.append("sphere >= :filter_sphere_min")
        params["filter_sphere_min"] = minimum
    if maximum is not None:
        conditions.append("sphere <= :filter_sphere_max")
        params["filter_sphere_max"] = maximum
    progression_predicates = {
        "normal": "progression = 0",
        "progression": "(progression & 1) <> 0",
        "useful": "(progression & 2) <> 0",
        "trap": "(progression & 4) <> 0",
    }
    if progression_values:
        predicates = [progression_predicates[value] for value in sorted(set(progression_values))]
        conditions.append(f"({' OR '.join(predicates)})")
    finders = sorted({str(value).strip() for value in (filter_finders or []) if str(value).strip()})
    if finders:
        placeholder_names: list[str] = []
        for index, value in enumerate(finders):
            key = f"filter_finder_{index}"
            placeholder_names.append(f":{key}")
            params[key] = value
        placeholders = ", ".join(placeholder_names)
        finder_column, receiver_column = "finder", "receiver"
        if use_player_ids:
            placeholders = (
                "SELECT id FROM room_players WHERE room_id = :room_id "
                f"AND player_slotname IN ({placeholders})"
            )
            finder_column, receiver_column = "finder_player_id", "receiver_player_id"
        if slot_match == "finder":
            conditions.append(f"{finder_column} IN ({placeholders})")
        elif slot_match == "receiver":
            conditions.append(f"{receiver_column} IN ({placeholders})")
        else:
            conditions.append(f"({finder_column} IN ({placeholders}) OR {receiver_column} IN ({placeholders}))")
    return "".join(f" AND {condition}" for condition in conditions), params


def _build_row_order_clause(
    sort_by: str, sort_dir: str, *, prioritize_progression: bool = False, include_limit: bool = True,
) -> str:
    sort_key = (sort_by or "").strip().lower()
    sort_map = {value: value for value in ("sphere", "finder", "receiver", "item", "location", "progression", "game")}
    selected_column = sort_map.get(sort_key, "sphere")
    selected_direction = "DESC" if (sort_dir or "").strip().lower() == "desc" else "ASC"
    fallback_columns = [column for column in ("sphere", "finder", "location") if column != selected_column]
    order_terms = [f"{_sort_column_expression(selected_column)} {selected_direction}"]
    order_terms.extend(f"{_sort_column_expression(column)} ASC" for column in fallback_columns)
    order_terms.append("id ASC")
    if prioritize_progression:
        order_terms.insert(0, "CASE WHEN (progression & 1) <> 0 THEN 0 ELSE 1 END ASC")
    return f" ORDER BY {', '.join(order_terms)}" + (" LIMIT 5000" if include_limit else "")


def _entry_display_expression(alias: str, kind: str) -> str:
    return (
        f"(CASE WHEN TRIM(COALESCE({alias}.entry_text, '')) = '' "
        f"THEN 'Unknown {kind} (ID:' || {alias}.entry_code::TEXT || ')' "
        f"ELSE {alias}.entry_text END)::VARCHAR(512)"
    )


def _entry_lookup_join(alias: str, reference: str) -> str:
    # Keep the lookup correlated so the planner uses the entry primary key
    # instead of hashing the complete shared datapackage entry table.
    return (
        f"JOIN LATERAL (SELECT entry_text, entry_code FROM fact_datapackage_entries "
        f"WHERE id = {reference} OFFSET 0) {alias} ON TRUE"
    )


def _build_detail_row_query(
    room_id: int,
    where_clause: str,
    filter_clause: str,
    sort_by: str,
    sort_dir: str,
    *,
    prioritize_progression: bool = False,
    show_logic: bool = False,
    logic_clause: str = "",
) -> str:
    sort_key = (sort_by or "").strip().lower()
    order_clause = _build_row_order_clause(
        sort_by, sort_dir, prioritize_progression=prioritize_progression, include_limit=False,
    )
    selection_columns = [
        "m.room_id", "m.id", "m.sphere", "m.progression", "m.check_status",
        "m.finder_player_id", "m.receiver_player_id", "m.item_entry_id", "finder.datapackage_id",
        "finder.player_slotname AS finder",
        f"{_entry_display_expression('location_entry', 'Location')} AS location",
        "location_entry.entry_code AS location_entry_code",
    ]
    selection_joins = [
        "JOIN room_players finder ON finder.id = m.finder_player_id AND finder.room_id = m.room_id",
        _entry_lookup_join("location_entry", "m.location_entry_id"),
    ]
    display_columns = ["selected.id", "selected.sphere", "selected.progression", "selected.finder"]
    source_table = f'"{room_tables.master_table_name(room_id)}"'
    if show_logic:
        if logic_clause:
            source_table = "room_items_logic"
            filter_clause += logic_clause
            selection_columns.append("m.in_logic")
        else:
            # Display-only logic can reuse the finder already joined for the slot name.
            selection_columns.append(
                "(finder.in_logic_sphere IS NULL OR m.sphere <= finder.in_logic_sphere) AS in_logic"
            )
        if sort_key == "sphere":
            # Keep sphere ordering available for incremental sorting before resolving display names.
            direction = "DESC" if (sort_dir or "").strip().lower() == "desc" else "ASC"
            source_table = f"""(
                    SELECT * FROM {source_table}
                    WHERE room_id = :room_id AND {where_clause}{filter_clause}
                    ORDER BY sphere {direction}
                )"""
            filter_clause = ""
        display_columns.append("selected.in_logic")
    display_joins = []
    optional_columns = (
        (
            "receiver", sort_key == "receiver", "receiver.player_slotname",
            "JOIN room_players receiver ON receiver.id = {source}.receiver_player_id "
            "AND receiver.room_id = {source}.room_id",
        ),
        (
            "item", sort_key == "item", _entry_display_expression("item_entry", "Item"),
            _entry_lookup_join("item_entry", "{source}.item_entry_id"),
        ),
        (
            "game", sort_key == "game", "finder_dp.game",
            "JOIN fact_datapackages finder_dp ON finder_dp.id = {source}.datapackage_id",
        ),
    )
    for name, needed_for_selection, expression, join in optional_columns:
        if needed_for_selection:
            selection_columns.append(f"{expression} AS {name}")
            source = "finder" if name == "game" else "m"
            selection_joins.append(join.format(source=source))
            display_columns.append(f"selected.{name}")
        else:
            display_joins.append(join.format(source="selected"))
            display_columns.append(f"{expression} AS {name}")
    display_columns.extend(["selected.location", "selected.location_entry_code", "selected.check_status"])
    selection_columns_sql = ",\n                    ".join(selection_columns)
    selection_joins_sql = "\n                ".join(selection_joins)
    display_columns_sql = ",\n                ".join(display_columns)
    display_joins_sql = "\n            ".join(display_joins)
    # Filters and the complete ordering must run before materializing the limit.
    # The final ordering restores the same order after the display-only joins.
    return f"""
        WITH selected AS MATERIALIZED (
            SELECT * FROM (
                SELECT
                    {selection_columns_sql}
                FROM {source_table} m
                {selection_joins_sql}
                WHERE m.room_id = :room_id AND {where_clause}
            ) candidates
            WHERE TRUE{filter_clause}
            {order_clause} LIMIT 5000
        )
        SELECT * FROM (
            SELECT
                {display_columns_sql}
            FROM selected
            {display_joins_sql}
        ) displayed
        {order_clause}
    """


def _execute_row_query(room_id: int, query: str, params: dict, *, warning_message: str) -> list:
    with session_scope() as db_session:
        try:
            rows = db_session.execute(text(query), params).mappings().all()
        except Exception:
            if room_live_updates.strict_reads_enabled():
                raise
            logger.warning(warning_message, room_id, exc_info=True)
            return []
    return rows


def _format_masterdata_row(row) -> dict:
    location_text = str(row.get("location") or "").strip()
    location_code = row.get("location_entry_code")
    if not location_text:
        if location_code is None:
            location_text = "Unknown Location"
        else:
            try:
                location_text = f"Unknown Location (ID:{int(location_code)})"
            except (TypeError, ValueError):
                location_text = "Unknown Location"
    return {
        "id": int(row["id"]),
        "sphere": int(row["sphere"]),
        "progression": int(row["progression"]),
        "is_progression": bool(int(row["progression"]) & 1),
        "progression_label": _progression_labels_from_mask(int(row["progression"])),
        "finder": str(row["finder"]),
        "receiver": str(row["receiver"]),
        "item": str(row["item"]),
        "location": location_text,
        "game": str(row["game"]),
    }


def get_unchecked_masterdata_rows(
    room_id: int,
    sort_by: str,
    sort_dir: str,
    filter_sphere_min: str,
    filter_sphere_max: str,
    filter_progression_values: list[str],
    filter_finders: list[str],
    filter_match_receiver: bool = True,
    allow_progression_filter: bool = True,
    prioritize_progression_fillers: bool = True,
    *,
    view_mode: str,
    show_logic: bool = False,
    logic_filter: str = "all",
    current_sphere: int | None = None,
) -> list[dict]:
    if view_mode not in {"open", "marked"}:
        raise ValueError(f"Unsupported room row view mode: {view_mode!r}")
    if int(room_id) < 1:
        return []

    sphere_bounds = _parse_sphere_bounds(filter_sphere_min, filter_sphere_max)
    if sphere_bounds is None:
        return []
    progression_values = room_filters.normalize_progression_values(filter_progression_values, reject_unknown=True)
    if progression_values is None:
        return []
    filter_clause, params = _build_row_filter_clause(
        sphere_bounds,
        progression_values if allow_progression_filter else [],
        filter_finders,
        "both" if filter_match_receiver else "finder",
        use_player_ids=True,
    )
    where_clause = "check_status = 'Open'" if view_mode == "open" else "check_status IN ('Filler', 'Bugged')"
    show_logic = view_mode == "open" and show_logic
    logic_clause = ""
    if show_logic:
        if current_sphere is not None:
            logic_clause += " AND (sphere <= :current_sphere OR in_logic)"
            params["current_sphere"] = current_sphere
        if logic_filter == "in":
            logic_clause += " AND in_logic"
        elif logic_filter == "out":
            logic_clause += " AND NOT in_logic"
    query = _build_detail_row_query(
        room_id, where_clause, filter_clause, sort_by, sort_dir,
        prioritize_progression=view_mode == "marked" and prioritize_progression_fillers,
        show_logic=show_logic,
        logic_clause=logic_clause,
    )
    rows = _execute_row_query(
        room_id, query, {**params, "room_id": int(room_id)}, warning_message="Could not load unchecked masterdata rows for room_id=%s",
    )
    result = []
    for row in rows:
        entry = _format_masterdata_row(row)
        entry["check_status"] = str(row.get("check_status") or "")
        if show_logic:
            entry["in_logic"] = bool(row["in_logic"])
        result.append(entry)
    return result


def get_checked_masterdata_rows(
    room_id: int,
    sort_by: str,
    sort_dir: str,
    filter_sphere_min: str,
    filter_sphere_max: str,
    filter_progression_values: list[str],
    filter_finders: list[str],
    filter_slot_match: str = "both",
) -> list[dict]:
    if int(room_id) < 1:
        return []

    sphere_bounds = _parse_sphere_bounds(filter_sphere_min, filter_sphere_max)
    if sphere_bounds is None:
        return []
    progression_values = room_filters.normalize_progression_values(filter_progression_values, reject_unknown=True)
    if progression_values is None:
        return []
    slot_match = room_filters.normalize_slot_match(filter_slot_match)
    filter_clause, params = _build_row_filter_clause(
        sphere_bounds, progression_values, filter_finders, slot_match, use_player_ids=True,
    )
    query = _build_detail_row_query(
        room_id, "check_status IN ('Checked', 'Release')", filter_clause, sort_by, sort_dir,
    )
    rows = _execute_row_query(
        room_id, query, {**params, "room_id": int(room_id)}, warning_message="Could not load checked masterdata rows for room_id=%s",
    )
    return [_format_masterdata_row(row) for row in rows]
