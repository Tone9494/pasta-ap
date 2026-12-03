"""Read, resolve and persist per-room filters in the Flask session."""

from flask import redirect, request, session, url_for

from features.core import config, pages, performance, room_claims, room_filters, room_metadata


ROOM_FILTER_SESSION_PREFIX = "room_filters"

COLLECTED_FILTER_SESSION_PREFIX = "room_collected_filters"

OPEN_FILTER_SESSION_PREFIX = "room_open_filters"

FILTER_FINDER_BITS_VERSION = "b1"


def _room_filter_session_key(room_id: int) -> str:
    return f"{ROOM_FILTER_SESSION_PREFIX}:{int(room_id)}"


def _parse_room_id_from_room_filter_key(session_key: str) -> int | None:
    prefix = f"{ROOM_FILTER_SESSION_PREFIX}:"
    key_value = str(session_key or "")
    if not key_value.startswith(prefix):
        return None
    room_part = key_value[len(prefix) :].strip()
    if not room_part.isascii() or not room_part.isdigit():
        return None
    try:
        return int(room_part)
    except ValueError:
        return None


def prune_room_filter_states_for_room(active_room_id: int) -> None:
    active_room_id_value = int(active_room_id)
    prefixes = [f"{ROOM_FILTER_SESSION_PREFIX}:", f"{COLLECTED_FILTER_SESSION_PREFIX}:", f"{OPEN_FILTER_SESSION_PREFIX}:"]
    keys_to_remove: list[str] = []
    for session_key in list(session.keys()):
        key_text = str(session_key or "")
        if not any(key_text.startswith(prefix) for prefix in prefixes):
            continue
        key_room_id = _parse_room_id_from_room_filter_key(key_text)
        if key_room_id is None:
            # Remove unknown/legacy filter keys to keep cookie usage small and deterministic.
            keys_to_remove.append(key_text)
            continue
        if key_room_id != active_room_id_value:
            keys_to_remove.append(key_text)
    for key in keys_to_remove:
        session.pop(key, None)


def get_room_filter_state(room_id: int) -> dict[str, object]:
    key = _room_filter_session_key(room_id)
    state = session.get(key)
    if not isinstance(state, dict):
        return {}
    cleaned = dict(state)
    for field in ("filter_sphere_min", "filter_sphere_max"):
        if field not in cleaned:
            continue
        try:
            room_filters.parse_sphere_filter(cleaned[field])
        except ValueError:
            cleaned.pop(field)
    if cleaned != state:
        session[key] = cleaned
        return cleaned
    return state


def _save_room_filter_state(room_id: int, state: dict[str, object]) -> None:
    key = _room_filter_session_key(room_id)
    current = session.get(key)
    merged: dict[str, object] = dict(current) if isinstance(current, dict) else {}
    merged.update(state)
    session[key] = merged


def _sphere_filters_from_form() -> dict[str, str]:
    filters = {}
    for field in ("filter_sphere_min", "filter_sphere_max"):
        value = request.form.get(field, "") or ""
        room_filters.parse_sphere_filter(value)
        filters[field] = value.strip()
    return filters


def _build_open_filter_state_from_form(*, include_summary_progression: bool) -> dict[str, object]:
    selected_slots = [str(v).strip() for v in request.form.getlist("filter_finder") if str(v).strip()]
    selected_progressions = [str(v).strip() for v in request.form.getlist("filter_progression") if str(v).strip()]
    mine_toggle_values = [str(v).strip() for v in request.form.getlist("filter_finder_mine")]
    include_mine = _read_collected_mine_toggle(mine_toggle_values, default_when_missing=True)
    state: dict[str, object] = {
        "sort_by": (request.form.get("sort_by", "sphere") or "sphere").strip().lower(),
        "sort_dir": (request.form.get("sort_dir", "asc") or "asc").strip().lower(),
        **_sphere_filters_from_form(),
        "filter_progression_values": selected_progressions,
        "filter_finder": selected_slots,
        "filter_finder_mine": include_mine,
    }
    if include_summary_progression:
        state["summary_progression"] = config.to_bool(request.form.get("summary_progression", "false"))
    return state


def _build_persisted_slot_filter_state(
    *,
    submitted_state: dict[str, object],
    selected_slots: list[str],
    include_mine: bool,
    available_finders: list[str],
    claimed_slots: set[str],
) -> dict[str, object]:
    selected_set = {str(value).strip() for value in (selected_slots or []) if str(value).strip()}
    claimed_set = {str(value).strip() for value in (claimed_slots or set()) if str(value).strip()}

    state_copy = dict(submitted_state)
    if include_mine:
        selected_set.update(claimed_set)

    state_copy["filter_finder"] = []
    state_copy["filter_finder_mine"] = False
    state_copy["filter_finder_all"] = False
    state_copy["filter_finder_bits"] = _encode_slot_filter_bits(
        selected_set,
        available_finders,
    )
    return state_copy


def _canonical_filter_slot_order(available_finders: list[str]) -> list[str]:
    slots = {str(value).strip() for value in (available_finders or []) if str(value).strip()}
    return sorted(slots, key=lambda value: (value.casefold(), value))


def _encode_slot_filter_bits(selected_slots: set[str], available_finders: list[str]) -> str:
    slot_order = _canonical_filter_slot_order(available_finders)
    selected_set = {str(value).strip() for value in (selected_slots or set()) if str(value).strip()}
    slot_count = len(slot_order)
    if slot_count < 1:
        return f"{FILTER_FINDER_BITS_VERSION}:0:0"

    bit_text = "".join("1" if slot in selected_set else "0" for slot in slot_order)
    hex_width = max(1, (slot_count + 3) // 4)
    hex_value = format(int(bit_text, 2), f"0{hex_width}x")
    return f"{FILTER_FINDER_BITS_VERSION}:{slot_count}:{hex_value}"


def _decode_slot_filter_bits(raw_value: object, available_finders: list[str]) -> list[str] | None:
    if not isinstance(raw_value, str):
        return None
    parts = raw_value.strip().split(":")
    if len(parts) != 3 or parts[0] != FILTER_FINDER_BITS_VERSION:
        return None

    slot_order = _canonical_filter_slot_order(available_finders)
    try:
        stored_count = int(parts[1])
        bit_value = int(parts[2], 16)
    except ValueError:
        return None
    if stored_count != len(slot_order) or stored_count < 0:
        return None
    if stored_count == 0 and bit_value != 0:
        return None
    if stored_count and bit_value >= (1 << stored_count):
        return None

    bit_text = format(bit_value, f"0{stored_count}b")[-stored_count:] if stored_count else ""
    if len(bit_text) != stored_count:
        return None
    return [slot for slot, bit in zip(slot_order, bit_text) if bit == "1"]


def _default_filter_finders(claimed_slots: set[str], available_finders: list[str]) -> list[str]:
    available_set = set(_canonical_filter_slot_order(available_finders))
    claimed_set = {str(value).strip() for value in (claimed_slots or set()) if str(value).strip()}
    return sorted(
        [slot for slot in claimed_set if slot in available_set],
        key=lambda value: (value.casefold(), value),
    )


def resolve_persisted_filter_finders(
    state: dict[str, object],
    available_finders: list[str],
    claimed_slots: set[str],
) -> tuple[list[str], bool, bool]:
    if "live_finders" in state:
        selected_finders = list(available_finders) if state.get("live_all_finders") else list(state["live_finders"])
    else:
        selected_finders = _decode_slot_filter_bits(state.get("filter_finder_bits"), available_finders)
    if selected_finders is None:
        selected_finders = _default_filter_finders(claimed_slots, available_finders)

    selected_set = {str(value).strip() for value in selected_finders if str(value).strip()}
    available_set = set(_canonical_filter_slot_order(available_finders))
    claimed_set = {
        str(value).strip()
        for value in (claimed_slots or set())
        if str(value).strip() and str(value).strip() in available_set
    }

    include_all = bool(available_set) and selected_set == available_set
    include_mine = selected_set == claimed_set
    if include_all:
        include_mine = False
    return sorted(selected_set, key=lambda value: (value.casefold(), value)), include_mine, include_all


def handle_open_filter_post(
    *,
    room_id: int,
    room_seed: str,
    is_admin_route: bool,
    is_marked_mode: bool,
    include_receivers: bool,
    redirect_endpoint: str,
):
    if request.method != "POST":
        return None
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400
    action = (request.form.get("filter_action") or "apply").strip().lower()
    if action == "clear":
        if is_marked_mode:
            return redirect(url_for(redirect_endpoint, room_seed=room_seed))
        _clear_all_room_filter_states(room_id)
        return redirect(url_for(redirect_endpoint, room_seed=room_seed))

    try:
        submitted_state = _build_open_filter_state_from_form(include_summary_progression=is_admin_route)
    except ValueError:
        return "Invalid sphere filter.", 400
    selected_slots = _normalize_collected_filter_finders(submitted_state.get("filter_finder"))
    include_mine = bool(submitted_state.get("filter_finder_mine", True))
    viewer_id = pages.get_viewer_id()
    with performance.request_phase("load_claims"):
        claimed_slots = room_claims.get_claimed_slotnames_for_user_room(viewer_id, room_id) if viewer_id else set()
    with performance.request_phase("load_room_metadata"):
        view_metadata = room_metadata.get_room_view_metadata(
            room_id,
            filter_mode="marked" if is_marked_mode else "open",
            include_receivers=include_receivers,
        )
        open_filter_options = view_metadata["filter_options"]
    available_finders = [str(value).strip() for value in (open_filter_options.get("finders") or []) if str(value).strip()]
    submitted_state["filter_finder_all"] = False
    state_to_persist = _build_persisted_slot_filter_state(
        submitted_state=submitted_state,
        selected_slots=selected_slots,
        include_mine=include_mine,
        available_finders=available_finders,
        claimed_slots=claimed_slots,
    )
    if is_marked_mode:
        state_to_persist["_room_metadata"] = view_metadata
        return state_to_persist
    _save_room_filter_state(room_id, state_to_persist)
    return redirect(url_for(redirect_endpoint, room_seed=room_seed))


def _normalize_collected_filter_finders(raw_value: object) -> list[str]:
    if not isinstance(raw_value, list):
        return []
    return [str(v).strip() for v in raw_value if str(v).strip()]


def _read_collected_mine_toggle(raw_values: list[str] | None = None, default_when_missing: bool = True) -> bool:
    values = raw_values
    if values is None:
        values = [str(v).strip() for v in request.args.getlist("filter_finder_mine")]
    raw_values = [str(v).strip() for v in values]
    cleaned_values = [v for v in raw_values if v != ""]
    if not cleaned_values:
        return default_when_missing
    return any(config.to_bool(value) for value in cleaned_values)


def _clear_all_room_filter_states(room_id: int) -> None:
    room_id_value = int(room_id)
    session.pop(_room_filter_session_key(room_id_value), None)


def _build_collected_filter_state_from_form() -> dict[str, object]:
    selected_slots = [str(v).strip() for v in request.form.getlist("filter_finder") if str(v).strip()]
    selected_progressions = [str(v).strip() for v in request.form.getlist("filter_progression") if str(v).strip()]
    mine_toggle_values = [str(v).strip() for v in request.form.getlist("filter_finder_mine")]
    include_mine = _read_collected_mine_toggle(mine_toggle_values, default_when_missing=True)
    return {
        "sort_by": (request.form.get("sort_by", "sphere") or "sphere").strip().lower(),
        "sort_dir": (request.form.get("sort_dir", "asc") or "asc").strip().lower(),
        **_sphere_filters_from_form(),
        "filter_progression_values": selected_progressions,
        "filter_finder": selected_slots,
        "filter_finder_mine": include_mine,
        "filter_slot_match": room_filters.normalize_slot_match(request.form.get("filter_slot_match", "both")),
    }


def handle_collected_filter_post(
    *,
    room_id: int,
    room_seed: str,
    redirect_endpoint: str,
):
    if request.method != "POST":
        return None
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400
    action = (request.form.get("filter_action") or "apply").strip().lower()
    if action == "clear":
        _clear_all_room_filter_states(room_id)
        return redirect(url_for(redirect_endpoint, room_seed=room_seed))

    try:
        submitted_state = _build_collected_filter_state_from_form()
    except ValueError:
        return "Invalid sphere filter.", 400
    selected_slots = _normalize_collected_filter_finders(submitted_state.get("filter_finder"))
    include_mine = bool(submitted_state.get("filter_finder_mine", True))
    viewer_id = pages.get_viewer_id()
    with performance.request_phase("load_claims"):
        claimed_slots = room_claims.get_claimed_slotnames_for_user_room(viewer_id, room_id) if viewer_id else set()
    with performance.request_phase("load_room_metadata"):
        collected_filter_options = room_metadata.get_checked_masterdata_filter_options(room_id)
    available_finders = [
        str(value).strip()
        for value in (collected_filter_options.get("finders") or [])
        if str(value).strip()
    ]
    submitted_state["filter_finder_all"] = False
    state_to_persist = _build_persisted_slot_filter_state(
        submitted_state=submitted_state,
        selected_slots=selected_slots,
        include_mine=include_mine,
        available_finders=available_finders,
        claimed_slots=claimed_slots,
    )
    _save_room_filter_state(room_id, state_to_persist)
    return redirect(url_for(redirect_endpoint, room_seed=room_seed))
