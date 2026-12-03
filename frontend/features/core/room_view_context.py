"""Prepare room tables, filter options and sphere summaries for rendering."""

from flask import url_for

from features.core import (
    performance,
    room_claims,
    room_filter_state,
    room_filters,
    room_metadata,
    room_queries,
    room_spheres,
)


COLLECTED_LOCATIONS_QUERY_LIMIT = 5000

OPEN_LOCATIONS_QUERY_LIMIT = 5000


def _apply_auto_sphere_limit(raw_filter_sphere_max: str, auto_sphere_max: int | None) -> str:
    raw_value = (raw_filter_sphere_max or "").strip()
    try:
        parsed_value = room_filters.parse_sphere_filter(raw_value)
    except ValueError:
        parsed_value = None
    if auto_sphere_max is None:
        return raw_value if parsed_value is not None else ""
    if parsed_value is not None:
        return str(min(parsed_value, int(auto_sphere_max)))
    return str(int(auto_sphere_max))


def _apply_sphere_cap_to_filter_options(options: dict, effective_filter_sphere_max: str) -> dict:
    try:
        sphere_cap = room_filters.parse_sphere_filter(str(effective_filter_sphere_max or ""))
    except ValueError:
        return options
    if sphere_cap is None:
        return options
    spheres = [int(value) for value in (options.get("spheres") or []) if int(value) <= sphere_cap]
    return {
        "spheres": spheres,
        "progressions": options.get("progressions") or [],
        "finders": options.get("finders") or [],
    }


def _mark_summary_slot_count_links(
    summary: dict[str, object],
    *,
    room_seed: str,
    max_clickable_sphere: int | None,
    progression_only: bool,
    admin_view: bool = False,
    enabled: bool = True,
) -> dict[str, object]:
    rows = summary.get("rows")
    if not isinstance(rows, list):
        return summary
    for row in rows:
        if not isinstance(row, dict):
            continue
        sphere_value = int(row.get("sphere") or 0)
        is_single_sphere = int(row.get("sphere_start") or 0) == int(row.get("sphere_end") or 0)
        is_complete = bool(row.get("is_complete"))
        is_allowed = max_clickable_sphere is None or sphere_value <= int(max_clickable_sphere)
        can_open = bool(enabled and is_single_sphere and not is_complete and sphere_value > 0 and is_allowed)
        slot_counts_url = ""
        if can_open:
            query_parts = []
            if progression_only:
                query_parts.append("progression=1")
            if admin_view:
                query_parts.append("admin=1")
            slot_counts_url = url_for("room_sphere_slot_counts", room_seed=room_seed, sphere=sphere_value)
            if query_parts:
                slot_counts_url += "?" + "&".join(query_parts)
        row["slot_counts_url"] = slot_counts_url
        row["slot_counts_enabled"] = can_open
    return summary


def build_admin_room_table(
    room: dict,
    admin_view_mode: str,
    claimed_slots: set[str],
    filter_state: dict[str, object] | None = None,
) -> dict:
    room_id = int(room["id"])
    state = filter_state if isinstance(filter_state, dict) else {}
    mode = (admin_view_mode or "").strip().lower()
    if mode not in {"all", "marked"}:
        mode = "all"
    filler_scope = "marked" if mode == "marked" else "all"
    filter_sphere_min = (str(state.get("filter_sphere_min") or "")).strip()
    filter_sphere_max = (str(state.get("filter_sphere_max") or "")).strip()
    sort_by = (str(state.get("sort_by") or "sphere")).strip().lower()
    sort_dir = (str(state.get("sort_dir") or "asc")).strip().lower()
    selected_progressions = room_filters.normalize_progression_values(state.get("filter_progression_values"))
    show_marked_fillers_only = filler_scope == "marked"
    effective_filter_sphere_max = filter_sphere_max
    show_all_columns_in_admin_table = show_marked_fillers_only
    summary_progression = bool(state.get("summary_progression", False))
    show_column_progression = show_all_columns_in_admin_table or bool(room.get("show_column_progression"))
    show_column_receiver = show_all_columns_in_admin_table or bool(room.get("show_column_receiver"))
    show_column_item = show_all_columns_in_admin_table or bool(room.get("show_column_item"))
    view_metadata = state.get("_room_metadata")
    if not (
        isinstance(view_metadata, dict)
        and isinstance(view_metadata.get("sphere_rows"), list)
        and isinstance(view_metadata.get("filter_options"), dict)
    ):
        with performance.request_phase("load_room_metadata"):
            view_metadata = room_metadata.get_room_view_metadata(
                room_id,
                filter_mode="marked" if show_marked_fillers_only else "open",
                include_receivers=show_column_receiver,
            )
    filter_options = view_metadata["filter_options"]
    selected_slots, include_mine, include_all_finders = room_filter_state.resolve_persisted_filter_finders(
        state,
        [str(v) for v in (filter_options.get("finders") or [])],
        claimed_slots,
    )
    effective_slots = selected_slots
    effective_slots_for_query = [] if include_all_finders else effective_slots
    sort_by_options: list[tuple[str, str]] = [
        ("sphere", "Sphere"),
        ("finder", "Finder"),
        ("location", "Location"),
        ("game", "Game"),
    ]
    if show_column_receiver:
        sort_by_options.append(("receiver", "Receiver"))
    if show_column_item:
        sort_by_options.append(("item", "Item"))
    if show_column_progression:
        sort_by_options.append(("progression", "Progression"))
    allowed_sort_keys = {value for value, _label in sort_by_options}
    if sort_by not in allowed_sort_keys:
        sort_by = "sphere"
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "asc"
    effective_progression_filter_values = selected_progressions if show_column_progression else []
    if show_marked_fillers_only:
        available_spheres = [int(value) for value in (filter_options.get("spheres") or []) if int(value) > 0]
        if not filter_sphere_max and available_spheres:
            effective_filter_sphere_max = str(max(available_spheres))
        if not state:
            selected_slots = [str(v) for v in (filter_options.get("finders") or []) if str(v).strip()]
            effective_slots = selected_slots
            effective_slots_for_query = []
            include_mine = False
            include_all_finders = bool(selected_slots)
    with performance.request_phase("load_rows"):
        base_rows = room_queries.get_unchecked_masterdata_rows(
            room_id,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_sphere_min=filter_sphere_min,
            filter_sphere_max=effective_filter_sphere_max,
            filter_progression_values=effective_progression_filter_values,
            filter_finders=effective_slots_for_query,
            filter_match_receiver=show_column_receiver,
            allow_progression_filter=show_column_progression,
            view_mode="marked" if show_marked_fillers_only else "open",
        )
    ui_filter_finders = (
        [str(v) for v in (filter_options.get("finders") or []) if str(v).strip()]
        if include_all_finders
        else effective_slots
    )
    finder_display_options = _order_collected_finders_for_display(
        [str(v) for v in (filter_options.get("finders") or [])],
        ui_filter_finders,
    )
    with performance.request_phase("load_sphere_summary"):
        summary = room_spheres.get_sphere_summary(
            room_id,
            summary_progression,
            include_checked_filler=True,
            sphere_rows=view_metadata["sphere_rows"],
        )
    performance.set_request_workload_metric("result_row_count", len(base_rows))
    performance.set_request_workload_metric("filter_option_count", len(filter_options.get("finders") or []))
    performance.set_request_workload_metric("sphere_count", len(summary.get("rows") or []))
    performance.set_request_workload_metric("total_checks", int(summary.get("total_checks") or 0))
    _mark_summary_slot_count_links(
        summary,
        room_seed=str(room.get("seed") or ""),
        max_clickable_sphere=None,
        progression_only=summary_progression,
        admin_view=True,
        enabled=not show_marked_fillers_only,
    )
    return {
        "live_sphere_max": str(state.get("filter_sphere_max") or ""),
        "rows": base_rows,
        "limit_reached": len(base_rows) >= OPEN_LOCATIONS_QUERY_LIMIT,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "sort_by_options": sort_by_options,
        "filter_sphere_min": filter_sphere_min,
        "filter_sphere_max": effective_filter_sphere_max,
        "filter_progression_values": effective_progression_filter_values,
        "filter_finders": ui_filter_finders,
        "filter_finder_mine": include_mine,
        "filter_finder_all": include_all_finders,
        "claimed_slots": sorted(claimed_slots, key=lambda value: value.casefold()),
        "filler_scope": filler_scope,
        "admin_view_mode": mode,
        "filter_options": filter_options,
        "progression_filter_labels": dict(room_filters.PROGRESSION_FILTER_LABELS),
        "finder_display_options": finder_display_options,
        "summary_progression": summary_progression,
        "show_column_progression": show_column_progression,
        "show_column_receiver": show_column_receiver,
        "show_column_item": show_column_item,
        "summary": summary,
    }


def build_public_room_table(
    room: dict,
    claimed_slots: set[str],
    is_admin_viewer: bool,
    is_mobile_view: bool,
    filter_state: dict[str, object] | None = None,
    view_mode: str = "all",
) -> dict:
    room_id = int(room["id"])
    user_summary_mode = room.get("user_summary_mode") or "standard"
    state = filter_state if isinstance(filter_state, dict) else {}
    mode = (view_mode or "").strip().lower()
    if mode not in {"all", "marked"}:
        mode = "all"
    show_marked_fillers_only = mode == "marked"
    with performance.request_phase("load_room_metadata"):
        view_metadata = room_metadata.get_room_view_metadata(
            room_id,
            filter_mode="marked" if show_marked_fillers_only else "open",
            include_receivers=False,
        )
    with performance.request_phase("calculate_auto_sphere"):
        auto_sphere_max = room_spheres.get_room_auto_sphere_max(
            room_id,
            minimal_sphere_shown=room.get("minimal_sphere_shown"),
            sphere_rows=view_metadata["sphere_rows"],
        )
        # Missing metadata must not remove the user view's sphere limit.
        if auto_sphere_max is None:
            auto_sphere_max = 0
    filter_sphere_min = (str(state.get("filter_sphere_min") or "")).strip()
    filter_sphere_max = _apply_auto_sphere_limit(
        (str(state.get("filter_sphere_max") or "")).strip(),
        auto_sphere_max,
    )
    sort_by = (str(state.get("sort_by") or "sphere")).strip().lower()
    sort_dir = (str(state.get("sort_dir") or "asc")).strip().lower()
    filter_options = view_metadata["filter_options"]
    filter_options = _apply_sphere_cap_to_filter_options(
        filter_options,
        str(auto_sphere_max) if auto_sphere_max is not None else "",
    )
    selected_slots, include_mine, include_all_finders = room_filter_state.resolve_persisted_filter_finders(
        state,
        [str(v) for v in (filter_options.get("finders") or [])],
        claimed_slots,
    )
    effective_slots = selected_slots
    effective_slots_for_query = [] if include_all_finders else effective_slots
    if show_marked_fillers_only and not state:
        selected_slots = [str(v) for v in (filter_options.get("finders") or []) if str(v).strip()]
        effective_slots = selected_slots
        effective_slots_for_query = []
        include_mine = False
        include_all_finders = bool(selected_slots)
    sort_by_options: list[tuple[str, str]] = [
        ("sphere", "Sphere"),
        ("finder", "Finder"),
        ("location", "Location"),
        ("game", "Game"),
    ]
    allowed_sort_keys = {value for value, _label in sort_by_options}
    if sort_by not in allowed_sort_keys:
        sort_by = "sphere"
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "asc"
    with performance.request_phase("load_rows"):
        base_rows = room_queries.get_unchecked_masterdata_rows(
            room_id,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_sphere_min=filter_sphere_min,
            filter_sphere_max=filter_sphere_max,
            filter_progression_values=[],
            filter_finders=effective_slots_for_query,
            filter_match_receiver=False,
            allow_progression_filter=False,
            view_mode="marked" if show_marked_fillers_only else "open",
            prioritize_progression_fillers=False,
        )
    ui_filter_finders = (
        [str(v) for v in (filter_options.get("finders") or []) if str(v).strip()]
        if include_all_finders
        else effective_slots
    )
    finder_display_options = _order_collected_finders_for_display(
        [str(v) for v in (filter_options.get("finders") or [])],
        ui_filter_finders,
    )
    with performance.request_phase("load_sphere_summary"):
        summary = room_spheres.get_sphere_summary(
            room_id,
            False,
            include_checked_filler=True,
            sphere_rows=view_metadata["sphere_rows"],
            user_summary_mode=user_summary_mode,
            minimal_sphere_shown=room.get("minimal_sphere_shown"),
        )
    performance.set_request_workload_metric("result_row_count", len(base_rows))
    performance.set_request_workload_metric("filter_option_count", len(filter_options.get("finders") or []))
    performance.set_request_workload_metric("sphere_count", len(summary.get("rows") or []))
    performance.set_request_workload_metric("total_checks", int(summary.get("total_checks") or 0))
    _mark_summary_slot_count_links(
        summary,
        room_seed=str(room.get("seed") or ""),
        max_clickable_sphere=auto_sphere_max,
        progression_only=False,
        enabled=not show_marked_fillers_only and user_summary_mode == "standard",
    )
    return {
        "live_sphere_max": str(state.get("filter_sphere_max") or ""),
        "rows": base_rows,
        "limit_reached": len(base_rows) >= OPEN_LOCATIONS_QUERY_LIMIT,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "sort_by_options": sort_by_options,
        "filter_sphere_min": filter_sphere_min,
        "filter_sphere_max": filter_sphere_max,
        "filter_progression_values": [],
        "filter_finders": ui_filter_finders,
        "filter_finder_mine": include_mine,
        "filter_finder_all": include_all_finders,
        "user_view_mode": mode,
        "filler_scope": "marked" if show_marked_fillers_only else "all",
        "claimed_slots": sorted(claimed_slots, key=lambda value: value.casefold()),
        "filter_options": filter_options,
        "finder_display_options": finder_display_options,
        "summary_progression": False,
        "is_admin_user_view": is_admin_viewer,
        "can_show_admin_view": bool(is_admin_viewer) and not is_mobile_view,
        "is_mobile_view": is_mobile_view,
        "user_summary_mode": user_summary_mode,
        "summary": summary,
    }


def _order_collected_finders_for_display(all_finders: list[str], selected_finders: list[str]) -> list[str]:
    selected_set = {str(value).strip() for value in (selected_finders or []) if str(value).strip()}
    selected_first = [value for value in (all_finders or []) if value in selected_set]
    unselected_rest = [value for value in (all_finders or []) if value not in selected_set]
    return selected_first + unselected_rest


def _prepare_collected_room_table(
    room: dict,
    viewer_id: str,
    filter_state: dict[str, object] | None,
) -> tuple[dict, list[dict]]:
    room_id = int(room["id"])
    state = filter_state if isinstance(filter_state, dict) else {}
    sort_by = (str(state.get("sort_by") or "sphere")).strip().lower()
    sort_dir = (str(state.get("sort_dir") or "asc")).strip().lower()
    filter_sphere_min = (str(state.get("filter_sphere_min") or "")).strip()
    filter_sphere_max = (str(state.get("filter_sphere_max") or "")).strip()
    filter_progression_values = room_filters.normalize_progression_values(state.get("filter_progression_values"))
    filter_slot_match = room_filters.normalize_slot_match(state.get("filter_slot_match"))
    with performance.request_phase("load_claims"):
        claimed_slots = room_claims.get_claimed_slotnames_for_user_room(viewer_id, room_id) if viewer_id else set()
    with performance.request_phase("load_room_metadata"):
        view_metadata = room_metadata.get_room_view_metadata(
            room_id,
            filter_mode="checked",
            include_receivers=True,
            filter_spheres_all=True,
        )
        filter_options = view_metadata["filter_options"]
    selected_finders, include_mine, include_all_finders = room_filter_state.resolve_persisted_filter_finders(
        state,
        [str(v) for v in (filter_options.get("finders") or [])],
        claimed_slots,
    )
    effective_finders = selected_finders
    effective_finders_for_query = [] if include_all_finders else effective_finders
    with performance.request_phase("load_rows"):
        rows = room_queries.get_checked_masterdata_rows(
            room_id,
            sort_by,
            sort_dir,
            filter_sphere_min,
            filter_sphere_max,
            filter_progression_values,
            effective_finders_for_query,
            filter_slot_match,
        )
    ui_filter_finders = (
        [str(v) for v in (filter_options.get("finders") or []) if str(v).strip()]
        if include_all_finders
        else effective_finders
    )
    finder_display_options = _order_collected_finders_for_display(
        [str(v) for v in (filter_options.get("finders") or [])],
        ui_filter_finders,
    )
    return {
        "live_sphere_max": str(state.get("filter_sphere_max") or ""),
        "rows": rows,
        "limit_reached": len(rows) >= COLLECTED_LOCATIONS_QUERY_LIMIT,
        "sort_by": sort_by,
        "sort_dir": sort_dir,
        "filter_sphere_min": filter_sphere_min,
        "filter_sphere_max": filter_sphere_max,
        "filter_progression_values": filter_progression_values,
        "filter_finders": ui_filter_finders,
        "filter_finder_mine": include_mine,
        "filter_finder_all": include_all_finders,
        "filter_slot_match": filter_slot_match,
        "claimed_slots": sorted(claimed_slots, key=lambda value: value.casefold()),
        "filter_options": filter_options,
        "progression_filter_labels": dict(room_filters.PROGRESSION_FILTER_LABELS),
        "finder_display_options": finder_display_options,
        "summary_progression": False,
    }, view_metadata["sphere_rows"]


def _record_collected_table_workload(table: dict) -> None:
    summary = table["summary"]
    performance.set_request_workload_metric("claimed_slot_count", len(table["claimed_slots"]))
    performance.set_request_workload_metric("result_row_count", len(table["rows"]))
    performance.set_request_workload_metric("filter_option_count", len(table["filter_options"].get("finders") or []))
    performance.set_request_workload_metric("sphere_count", len(summary.get("rows") or []))
    performance.set_request_workload_metric("total_checks", int(summary.get("total_checks") or 0))


def build_admin_collected_room_table(room: dict, viewer_id: str, filter_state: dict[str, object] | None = None) -> dict:
    table, sphere_rows = _prepare_collected_room_table(room, viewer_id, filter_state)
    with performance.request_phase("load_sphere_summary"):
        summary = room_spheres.get_sphere_summary(
            int(room["id"]),
            False,
            include_checked_filler=True,
            sphere_rows=sphere_rows,
        )
    table.update({
        "filler_scope": "all",
        "admin_view_mode": "collected",
        "show_column_progression": True,
        "show_column_receiver": True,
        "show_column_item": True,
        "summary": summary,
        "user_toggle_endpoint": "room_user_collected",
        "current_route_endpoint": "room_admin_collected",
    })
    _record_collected_table_workload(table)
    return table


def build_public_collected_room_table(
    room: dict,
    is_admin_viewer: bool,
    is_mobile_view: bool,
    viewer_id: str,
    filter_state: dict[str, object] | None = None,
) -> dict:
    table, sphere_rows = _prepare_collected_room_table(room, viewer_id, filter_state)
    user_summary_mode = room.get("user_summary_mode") or "standard"
    with performance.request_phase("load_sphere_summary"):
        summary = room_spheres.get_sphere_summary(
            int(room["id"]),
            False,
            include_checked_filler=True,
            sphere_rows=sphere_rows,
            user_summary_mode=user_summary_mode,
            minimal_sphere_shown=room.get("minimal_sphere_shown"),
        )
    table.update({
        "is_admin_user_view": is_admin_viewer,
        "can_show_admin_view": bool(is_admin_viewer) and not is_mobile_view,
        "is_mobile_view": is_mobile_view,
        "user_summary_mode": user_summary_mode,
        "summary": summary,
        "admin_toggle_endpoint": "room_admin_collected",
        "current_route_endpoint": "room_user_collected",
    })
    _record_collected_table_workload(table)
    return table
