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
        if slot_match == "finder":
            conditions.append(f"finder IN ({placeholders})")
        elif slot_match == "receiver":
            conditions.append(f"receiver IN ({placeholders})")
        else:
            conditions.append(f"(finder IN ({placeholders}) OR receiver IN ({placeholders}))")
    return "".join(f" AND {condition}" for condition in conditions), params


def _build_row_order_clause(sort_by: str, sort_dir: str, *, prioritize_progression: bool = False) -> str:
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
    return f" ORDER BY {', '.join(order_terms)} LIMIT 5000"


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
    )
    where_clause = "check_status = 'Open'" if view_mode == "open" else "check_status IN ('Filler', 'Bugged')"
    query = (
        f"SELECT id, sphere, progression, finder, receiver, item, location, location_entry_code, game, check_status "
        f'FROM "{room_tables.master_view_name(room_id)}" '
        f"WHERE {where_clause}{filter_clause}"
    )
    query += _build_row_order_clause(
        sort_by, sort_dir, prioritize_progression=view_mode == "marked" and prioritize_progression_fillers,
    )
    rows = _execute_row_query(
        room_id, query, params, warning_message="Could not load unchecked masterdata rows for room_id=%s",
    )
    return [{**_format_masterdata_row(row), "check_status": str(row.get("check_status") or "")} for row in rows]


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
    filter_clause, params = _build_row_filter_clause(
        sphere_bounds, progression_values, filter_finders, room_filters.normalize_slot_match(filter_slot_match),
    )
    query = (
        f"SELECT id, sphere, progression, finder, receiver, item, location, location_entry_code, game "
        f'FROM "{room_tables.master_view_name(room_id)}" '
        f"WHERE check_status IN ('Checked', 'Release'){filter_clause}"
    )
    query += _build_row_order_clause(sort_by, sort_dir)
    rows = _execute_row_query(
        room_id, query, params, warning_message="Could not load checked masterdata rows for room_id=%s",
    )
    return [_format_masterdata_row(row) for row in rows]
