"""Read, resolve and persist per-room filters in the Flask session."""

from hashlib import blake2s

from flask import redirect, request, session, url_for

from features.core import config, pages, performance, room_claims, room_filters, room_metadata


ROOM_FILTER_SESSION_PREFIX = "room_filters"

COLLECTED_FILTER_SESSION_PREFIX = "room_collected_filters"

OPEN_FILTER_SESSION_PREFIX = "room_open_filters"

FILTER_FINDER_BITS_VERSION = "b2"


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
    for field in ("filter_finder", "filter_finder_mine", "filter_finder_all"):
        cleaned.pop(field, None)
    bits = cleaned.get("filter_finder_bits")
    if not isinstance(bits, str) or not bits.startswith(f"{FILTER_FINDER_BITS_VERSION}:"):
        cleaned.pop("filter_finder_bits", None)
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


def _build_open_filter_state_from_form(*, include_summary_filters: bool) -> dict[str, object]:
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
    if include_summary_filters:
        state["summary_progression"] = config.to_bool(request.form.get("summary_progression", "false"))
        state["summary_in_logic"] = config.to_bool(request.form.get("summary_in_logic", "false"))
    return state


def _slot_order_key(slot_order: list[str]) -> str:
    # A slot rename can change bit positions without changing the slot count.
    digest = blake2s("\0".join(slot_order).encode(), digest_size=12).hexdigest()
    return f"{FILTER_FINDER_BITS_VERSION}:{digest}"


def _build_persisted_slot_filter_state(
    submitted_state: dict[str, object],
    view_metadata: dict,
    claimed_slots: set[str],
) -> dict[str, object]:
    state = dict(submitted_state)
    selected = set(state.pop("filter_finder"))
    if state.pop("filter_finder_mine"):
        selected.update(claimed_slots.intersection(view_metadata["filter_options"]["finders"]))

    slot_order = view_metadata["slot_order"]
    bits = "".join("1" if name in selected else "0" for name in slot_order)
    state["filter_finder_bits"] = f"{_slot_order_key(slot_order)}:{int(bits or '0', 2):x}"
    return state


def _decode_slot_filter_bits(raw_value: object, slot_order: list[str]) -> list[str] | None:
    if not isinstance(raw_value, str):
        return None
    key, _, encoded = raw_value.rpartition(":")
    if key != _slot_order_key(slot_order):
        return None
    try:
        value = int(encoded, 16)
    except ValueError:
        return None
    if value < 0 or value.bit_length() > len(slot_order):
        return None
    return [name for name, bit in zip(slot_order, f"{value:0{len(slot_order)}b}") if bit == "1"]


def resolve_persisted_filter_finders(
    state: dict[str, object],
    view_metadata: dict,
    claimed_slots: set[str],
) -> tuple[list[str], bool, bool]:
    available = view_metadata["filter_options"]["finders"]
    claimed = claimed_slots.intersection(available)
    if "live_finders" in state:
        include_all = bool(state.get("live_all_finders"))
        selected = available if include_all else state["live_finders"]
    else:
        slot_order = view_metadata["slot_order"]
        selected = _decode_slot_filter_bits(state.get("filter_finder_bits"), slot_order)
        if selected is None:
            selected = [name for name in available if name in claimed]
            include_all = bool(available) and selected == available
        else:
            # A subset may cover this view but must stay a subset on the next live update.
            include_all = bool(slot_order) and selected == slot_order
            if include_all:
                selected = available
    return selected, not include_all and set(selected) == claimed, include_all


def handle_open_filter_post(
    *,
    room_id: int,
    room_seed: str,
    is_admin_route: bool,
    is_marked_mode: bool,
    include_receivers: bool,
    redirect_endpoint: str,
    allow_logic: bool = False,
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
        submitted_state = _build_open_filter_state_from_form(include_summary_filters=is_admin_route)
    except ValueError:
        return "Invalid sphere filter.", 400
    if not is_marked_mode and (is_admin_route or allow_logic):
        submitted_state["filter_logic"] = room_filters.normalize_logic_filter(
            request.form.get("filter_logic"), admin=is_admin_route,
        )
    viewer_id = pages.get_viewer_id()
    with performance.request_phase("load_claims"):
        claimed_slots = room_claims.get_claimed_slotnames_for_user_room(viewer_id, room_id) if viewer_id else set()
    with performance.request_phase("load_room_metadata"):
        view_metadata = room_metadata.get_room_view_metadata(
            room_id,
            filter_mode="marked" if is_marked_mode else "open",
            include_receivers=include_receivers,
            include_summary_logic=is_marked_mode and bool(submitted_state.get("summary_in_logic")),
        )
    state_to_persist = _build_persisted_slot_filter_state(submitted_state, view_metadata, claimed_slots)
    if is_marked_mode:
        state_to_persist["_room_metadata"] = view_metadata
        return state_to_persist
    _save_room_filter_state(room_id, state_to_persist)
    return redirect(url_for(redirect_endpoint, room_seed=room_seed))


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
    viewer_id = pages.get_viewer_id()
    with performance.request_phase("load_claims"):
        claimed_slots = room_claims.get_claimed_slotnames_for_user_room(viewer_id, room_id) if viewer_id else set()
    with performance.request_phase("load_room_metadata"):
        view_metadata = room_metadata.get_room_view_metadata(
            room_id, filter_mode="checked", include_receivers=True, filter_spheres_all=True,
        )
    state_to_persist = _build_persisted_slot_filter_state(submitted_state, view_metadata, claimed_slots)
    _save_room_filter_state(room_id, state_to_persist)
    return redirect(url_for(redirect_endpoint, room_seed=room_seed))
