"""Render room pages and live fragments using the current Flask request."""

from datetime import datetime
from urllib.parse import urlencode

from flask import current_app, jsonify, redirect, render_template, request, session, url_for

from features.core import (
    config,
    pages,
    performance,
    room_claims,
    room_filter_state,
    room_live_updates,
    room_sync,
    room_view_context,
    rooms,
)


DASHBOARD_ROOM_MESSAGE_SESSION_KEY = "dashboard_room_message"

PRIVATE_ROOM_DASHBOARD_MESSAGE = "This room has been set to private by an admin."


def get_room_update_state_with_repair(room: dict) -> dict[str, object]:
    room_id = int(room["id"])
    update_state = room_sync.get_room_update_state(room_id)
    if not bool(update_state.get("read_ok")) or bool(update_state.get("has_row")):
        return update_state

    if not room_sync.ensure_room_update_row(room_id, str(room.get("tracker_link") or "")):
        return update_state
    return room_sync.get_room_update_state(room_id)


def _attach_room_update_metadata(room: dict) -> None:
    update_state = get_room_update_state_with_repair(room)
    room["refresh_request_pending"] = bool(update_state.get("request_pending"))
    room["view_revision"] = int(update_state.get("view_revision") or 0)
    room["last_update_iso"] = ""
    last_update_value = update_state.get("last_update")
    if isinstance(last_update_value, datetime):
        room["last_update_iso"] = str(last_update_value.isoformat())


def redirect_with_query_params(target_endpoint: str, room_seed: str):
    query = urlencode(request.args.to_dict(flat=False), doseq=True)
    return redirect(url_for(target_endpoint, room_seed=room_seed) + (f"?{query}" if query else ""))


def _redirect_without_admin_query_params(room_seed: str, target_endpoint: str):
    args = request.args.to_dict(flat=False)
    changed = False
    for key in ("filter_progression", "summary_progression", "summary_in_logic"):
        if key in args:
            args.pop(key)
            changed = True
    if not changed:
        return None
    query = urlencode(args, doseq=True)
    return redirect(url_for(target_endpoint, room_seed=room_seed) + (f"?{query}" if query else ""))


def _dashboard_message_for_missing_room(room_seed: str) -> str:
    archived_room = rooms.get_archived_room_by_seed(room_seed)
    if not archived_room:
        return "This room does not exist."

    room_status = str(archived_room.get("room_status") or "").strip().lower()
    if room_status == "delete":
        return "This room has been deleted."
    if room_status == "done":
        return "This room has already been completed."
    return "This room has already been completed or deleted."


def redirect_missing_room_to_dashboard(room_seed: str):
    session[DASHBOARD_ROOM_MESSAGE_SESSION_KEY] = _dashboard_message_for_missing_room(room_seed)
    return redirect(url_for("dashboard"))


def is_private_room_blocked(room: dict) -> bool:
    return bool(room.get("is_private")) and not bool(room.get("is_admin"))


def redirect_private_room_to_dashboard():
    session[DASHBOARD_ROOM_MESSAGE_SESSION_KEY] = PRIVATE_ROOM_DASHBOARD_MESSAGE
    return redirect(url_for("dashboard"))


def resolve_default_room_endpoint(room: dict) -> str:
    if bool(room.get("is_admin")):
        return "room_admin_all"
    return "room_user_all"


def _render_measured_room_template(template_name: str, **context) -> str:
    room = context["room"]
    context["room_live_config"] = {
        "view": (context["room_table"].get("current_route_endpoint") or request.endpoint).removeprefix("room_"),
        "revision": str(room.get("view_revision", 0)),
        "context_key": room_live_updates.context_key(room, pages.get_viewer_id()),
        "filters": room_live_updates.make_filter_state(context["room_table"]),
        "status_url": url_for("room_refresh_status", room_seed=room["seed"]),
        "data_url": url_for("room_live_data", room_seed=room["seed"]),
        "refresh_url": url_for("room_request_refresh", room_seed=room["seed"]),
    }
    with performance.request_phase("render_template"):
        rendered = render_template(template_name, **context)
    performance.set_request_workload_metric("rendered_chars", len(rendered))
    return rendered


def render_room_view(
    room_seed: str,
    *,
    target_kind: str,
):
    viewer_id = pages.get_viewer_id()
    with performance.request_phase("load_room_context"):
        room = rooms.get_room_view_context(room_seed, viewer_id)
    if not room:
        return redirect_missing_room_to_dashboard(room_seed)
    performance.set_request_room_id(int(room["id"]))
    if is_private_room_blocked(room):
        return redirect_private_room_to_dashboard()
    room_filter_state.prune_room_filter_states_for_room(int(room["id"]))


    if str(room.get("room_status") or "").strip().lower() == "done":
        return pages.render_dashboard(
            message="This room is already completed.",
            tracker_link_value=room["tracker_link"],
        )

    _attach_room_update_metadata(room)

    manual_refresh_requested = config.to_bool(request.args.get("refresh", "false"))
    if manual_refresh_requested and room.get("tracker_link"):
        room_sync.request_location_sync(
            int(room["id"]),
            str(room["tracker_link"]),
        )

    target = (target_kind or "").strip().lower()
    if target in {"admin_all", "admin_marked", "admin_collected"}:
        if not bool(room.get("is_admin")):
            fallback_endpoint = {
                "admin_collected": "room_user_collected",
                "admin_marked": "room_user_marked",
            }.get(target, "room_user_all")
            non_admin_redirect = _redirect_without_admin_query_params(room_seed, fallback_endpoint)
            if non_admin_redirect is not None:
                return non_admin_redirect
            return redirect_with_query_params(fallback_endpoint, room_seed)

        admin_mode = "all"
        if target == "admin_marked":
            admin_mode = "marked"
        elif target == "admin_collected":
            admin_mode = "collected"

        if admin_mode == "collected":
            post_result = room_filter_state.handle_collected_filter_post(
                room_id=int(room["id"]),
                room_seed=room_seed,
                redirect_endpoint="room_admin_collected",
            )
            if post_result is not None:
                return post_result
            filter_state = room_filter_state.get_room_filter_state(int(room["id"]))
            room_table = room_view_context.build_admin_collected_room_table(room, viewer_id, filter_state=filter_state)
            return _render_measured_room_template(
                "room_collected.html",
                room=room,
                room_table=room_table,
                is_admin_route=True,
            )

        open_filter_post_result = room_filter_state.handle_open_filter_post(
            room_id=int(room["id"]),
            room_seed=room_seed,
            is_admin_route=True,
            is_marked_mode=(admin_mode == "marked"),
            include_receivers=bool(room.get("show_column_receiver")) or admin_mode == "marked",
            redirect_endpoint="room_admin_marked" if admin_mode == "marked" else "room_admin_all",
        )
        if open_filter_post_result is not None:
            if isinstance(open_filter_post_result, dict):
                open_filter_state = open_filter_post_result
            else:
                return open_filter_post_result
        elif admin_mode == "marked":
            open_filter_state = {}
        else:
            open_filter_state = room_filter_state.get_room_filter_state(int(room["id"]))
        with performance.request_phase("load_claims"):
            claimed_slots, entries = room_claims.get_slot_filter_claims(viewer_id, int(room["id"]))
        performance.set_request_workload_metric("claimed_slot_count", len(claimed_slots))
        room_table = room_view_context.build_admin_room_table(room, admin_mode, claimed_slots, filter_state=open_filter_state)
        room_table["slot_groups"] = room_claims.build_slot_filter_groups(entries, viewer_id, room_table["finder_display_options"])
        room_table["current_route_endpoint"] = (
            "room_admin_marked" if admin_mode == "marked" else "room_admin_all"
        )
        room_table["user_toggle_endpoint"] = "room_user_marked" if admin_mode == "marked" else "room_user_all"
        return _render_measured_room_template("room_admin.html", room=room, room_table=room_table)

    is_user_marked = target == "user_marked"
    if target == "user_collected":
        public_endpoint = "room_user_collected"
        claimed_slots: set[str] = set()
    else:
        with performance.request_phase("load_claims"):
            claimed_slots, entries = room_claims.get_slot_filter_claims(viewer_id, int(room["id"]))
        performance.set_request_workload_metric("claimed_slot_count", len(claimed_slots))
        public_endpoint = "room_user_marked" if is_user_marked else "room_user_all"
    non_admin_redirect = _redirect_without_admin_query_params(room_seed, public_endpoint)
    if non_admin_redirect is not None:
        return non_admin_redirect

    if target == "user_collected":
        post_result = room_filter_state.handle_collected_filter_post(
            room_id=int(room["id"]),
            room_seed=room_seed,
            redirect_endpoint="room_user_collected",
        )
        if post_result is not None:
            return post_result
        filter_state = room_filter_state.get_room_filter_state(int(room["id"]))
        room_table = room_view_context.build_public_collected_room_table(
            room,
            bool(room.get("is_admin")),
            viewer_id,
            filter_state=filter_state,
        )
    else:
        open_filter_post_result = room_filter_state.handle_open_filter_post(
            room_id=int(room["id"]),
            room_seed=room_seed,
            is_admin_route=False,
            is_marked_mode=is_user_marked,
            include_receivers=False,
            allow_logic=room.get("in_logic_visibility") in {"highlight_only", "show_all_in_logic"},
            redirect_endpoint=public_endpoint,
        )
        if open_filter_post_result is not None:
            if isinstance(open_filter_post_result, dict):
                open_filter_state = open_filter_post_result
            else:
                return open_filter_post_result
        elif is_user_marked:
            open_filter_state = {}
        else:
            open_filter_state = room_filter_state.get_room_filter_state(int(room["id"]))
        room_table = room_view_context.build_public_room_table(
            room,
            claimed_slots,
            bool(room.get("is_admin")),
            filter_state=open_filter_state,
            view_mode="marked" if is_user_marked else "all",
        )
    if target == "user_collected":
        return _render_measured_room_template(
            "room_collected.html",
            room=room,
            room_table=room_table,
            is_admin_route=False,
        )

    room_table["slot_groups"] = room_claims.build_slot_filter_groups(entries, viewer_id, room_table["finder_display_options"])
    room_table["current_route_endpoint"] = public_endpoint
    room_table["admin_toggle_endpoint"] = "room_admin_marked" if is_user_marked else "room_admin_all"
    return _render_measured_room_template("room_public.html", room=room, room_table=room_table)


def build_room_live_data_response(room_seed: str):
    if request.content_length and request.content_length > 1024 * 1024:
        return jsonify({"ok": False}), 413
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"ok": False}), 400
    if not pages.validate_csrf_token(request.headers.get("X-CSRF-Token", "")):
        return jsonify({"ok": False, "message": "Invalid CSRF token.", "reload_required": True}), 400
    view = payload.get("view", "")
    if not isinstance(view, str) or view not in room_live_updates.VIEW_KINDS:
        return jsonify({"ok": False}), 400
    try:
        filters = room_live_updates.validate_filter_state(payload.get("filters"))
    except ValueError as error:
        return jsonify({"ok": False, "message": str(error)}), 400
    viewer_id = pages.get_viewer_id()
    for _attempt in range(2):
        with performance.request_phase("load_room_context"):
            room = rooms.get_room_view_context(room_seed, viewer_id)
        if not room:
            return jsonify({"ok": False}), 404
        performance.set_request_room_id(int(room["id"]))
        before = room_sync.get_room_update_state(int(room["id"]))
        if not before.get("read_ok") or not before.get("has_row"):
            return jsonify({"ok": False}), 503
        # Re-read context after the revision: metadata and rows must belong to the same version.
        room = rooms.get_room_view_context(room_seed, viewer_id)
        if not room:
            return jsonify({"ok": False}), 404
        is_admin = view.startswith("admin_")
        if is_private_room_blocked(room) or (is_admin and not room.get("is_admin")):
            return jsonify({"ok": False}), 403
        if room.get("room_status") not in {"ready", "stale"}:
            return jsonify({"ok": False}), 503
        mode = view.split("_", 1)[1]
        if mode == "collected":
            if is_admin:
                table = room_view_context.build_admin_collected_room_table(room, viewer_id, filters)
            else:
                table = room_view_context.build_public_collected_room_table(
                    room, bool(room.get("is_admin")), viewer_id, filters,
                )
            kind = "collected"
        else:
            with performance.request_phase("load_claims"):
                claims, entries = room_claims.get_slot_filter_claims(viewer_id, int(room["id"]))
            if is_admin:
                table = room_view_context.build_admin_room_table(room, mode, claims, filters)
                table["current_route_endpoint"] = "room_" + view
                table["user_toggle_endpoint"] = "room_user_" + mode
            else:
                table = room_view_context.build_public_room_table(room, claims, bool(room.get("is_admin")), filters, mode)
                table["current_route_endpoint"] = "room_" + view
                table["admin_toggle_endpoint"] = "room_admin_" + mode
            table["slot_groups"] = room_claims.build_slot_filter_groups(entries, viewer_id, table["finder_display_options"])
            kind = "admin" if is_admin else "public"
        context = {
            "room": room,
            "room_table": table,
            "is_admin_route": is_admin,
            "show_summary": table.get("user_summary_mode", "standard") != "hidden",
            "current_user": pages.get_user(),
            "csrf_token": session.get("csrf_token", ""),
        }
        with performance.request_phase("render_template"):
            fragments = {
                part: current_app.jinja_env.get_template(
                    "partials/room_heading.html" if part == "heading" else f"partials/room_{kind}_{part}.html"
                ).render(**context)
                for part in ("head", "rows", "summary", "heading", "limit")
            }
        after = room_sync.get_room_update_state(int(room["id"]))
        if not after.get("read_ok") or not after.get("has_row"):
            return jsonify({"ok": False}), 503
        if before.get("view_revision", 0) != after.get("view_revision", 0):
            continue
        spheres = table.get("filter_options", {}).get("spheres", [])
        performance.set_request_workload_metric("rendered_chars", sum(len(value) for value in fragments.values()))
        response = jsonify({
            "ok": True,
            "view_revision": str(after.get("view_revision", 0)),
            "context_key": room_live_updates.context_key(room, viewer_id),
            "fragments": fragments,
            "show_summary": context["show_summary"],
            "sphere_max_bound": max(spheres, default=1),
            "current_sphere": table.get("current_sphere"),
            "show_logic": bool(table.get("show_logic")),
            "filter_logic": table.get("filter_logic", "all"),
            "sphere_min": table.get("filter_sphere_min", ""),
            "sphere_max": table.get("filter_sphere_max", ""),
            "filter_options": table.get("filter_options", {}),
            "claimed_slots": table.get("claimed_slots", []),
            "slot_groups": table["slot_groups"],
            "sort_by_options": table.get("sort_by_options", []),
            "show_progression_filter": kind == "collected" or bool(table.get("show_column_progression")),
            "progression_filter_html": (
                current_app.jinja_env.get_template("partials/room_progression_filter.html").render(**context)
                if kind == "admin" else ""
            ),
        })
        response.headers["Cache-Control"] = "no-store"
        return response
    return jsonify({"ok": False, "message": "Room changed while loading."}), 409
