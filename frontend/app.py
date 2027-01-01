"""Flask entry point with application setup and HTTP routes."""

import logging
import sys
from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urlencode

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import requests
from flask import Flask, jsonify, redirect, render_template, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge
from sqlalchemy.exc import SQLAlchemyError

from features.core import (
    auth,
    checks,
    config,
    pages,
    performance,
    request_hooks,
    room_claims,
    room_fillers,
    room_followers,
    room_live_updates,
    room_metadata,
    room_releases,
    room_roundup,
    room_settings,
    room_spheres,
    room_sync,
    room_uploads,
    room_views,
    rooms,
)
from database.db import engine, init_db

logger = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = config.FLASK_SECRET_KEY
app.config["DEBUG"] = config.FLASK_DEBUG
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=30)
performance.register_database_query_measurement(engine)
init_db()

ROOM_EXTRACTED_DATA_DIR = Path(__file__).resolve().parent.parent / "room_extracted_data"
app.config["MAX_CONTENT_LENGTH"] = room_uploads.MAX_UPLOAD_REQUEST_BYTES
request_hooks.register(app)


LINK_ONLY_ROOM_DASHBOARD_MESSAGE = "This room is locked. Please use the direct room link."
ROOM_CREATION_DENIED_MESSAGE = (
    "Your account does not have permission to create new rooms. Please contact an administrator."
)


# Small helpers used by the routes below.

RELEASE_FILLERS = "release_all_user_fillers"
RELEASE_SPHERE = "release_active_sphere"


def _render_manage_room_release(
    room: dict,
    *,
    release_message: str,
    release_field_errors: dict[str, str],
    current_sphere: int | None,
    room_port_value: str,
    room_password_value: str,
    only_creator_can_release: bool,
    release_controls_locked: bool,
    is_room_creator: bool,
):
    previews = {}
    if not release_controls_locked:
        room_id = int(room["id"])
        previews[RELEASE_FILLERS] = room_releases.get_release_preview(room_id, None)
        if current_sphere is not None:
            previews[RELEASE_SPHERE] = room_releases.get_release_preview(room_id, current_sphere)

    return render_template(
        "manage_room.html",
        room=room,
        manage_section="release",
        room_admin_followers=[],
        release_message=release_message,
        release_field_errors=release_field_errors,
        release_sphere=current_sphere,
        release_previews=previews,
        room_port_value=room_port_value,
        room_password_value=room_password_value,
        only_creator_can_release=only_creator_can_release,
        release_controls_locked=release_controls_locked,
        is_room_creator=is_room_creator,
    )


def _lookup_room_for_tracker_input(tracker_link: str, *, retry_room_id: int = 0) -> tuple[dict | None, str]:
    try:
        room = rooms.get_tracker_link_by_tracker_link(tracker_link)
        if not room:
            return None, ""
        if room.get("is_link_only") and not (retry_room_id > 0 and int(room.get("id") or 0) == retry_room_id):
            return room, LINK_ONLY_ROOM_DASHBOARD_MESSAGE
        if room.get("is_private"):
            user = pages.get_user() or {}
            user_id = str(user.get("id") or "").strip()
            if not user_id:
                return room, room_views.PRIVATE_ROOM_DASHBOARD_MESSAGE
            with room_live_updates.strict_reads():
                context = rooms.get_room_view_context(room["seed"], user_id)
            if not context or not context.get("is_admin"):
                return room, room_views.PRIVATE_ROOM_DASHBOARD_MESSAGE
        return room, ""
    except room_settings.RoomOptionsReadError:
        raise
    except Exception:
        logger.exception("Could not check room visibility for tracker input.")
        return None, "Room visibility could not be checked. Please try again later."


def _get_failed_admin_room_for_user(user_id: str, room_id: int) -> dict | None:
    room_id_value = int(room_id)
    if not user_id or room_id_value < 1:
        return None
    followed_rooms = room_followers.get_followed_rooms_for_user(user_id)
    for room in followed_rooms:
        if int(room.get("room_id") or 0) != room_id_value:
            continue
        if not bool(room.get("is_admin")):
            return None
        if str(room.get("room_status") or "").strip().lower() != "failed":
            return None
        return room
    return None


def _parse_release_room_port(raw_room_port: str) -> tuple[int | None, str | None]:
    room_port_value = (raw_room_port or "").strip()
    if not room_port_value:
        return None, "Room port must not be empty."
    if not room_port_value.isdigit():
        return None, "Room port must be a positive number."
    room_port_int = int(room_port_value)
    if room_port_int <= 0:
        return None, "Room port must be a positive number."
    return room_port_int, None


def _build_manage_room_release_context(room: dict, user_id: str) -> dict[str, object]:
    room_id_value = int(room["id"])
    current_sphere = room_spheres.get_release_sphere_for_room(room_id_value)
    release_settings = room_releases.get_room_release_settings(room_id_value)
    release_settings_has_row = bool(release_settings.get("has_row"))
    is_room_creator = user_id == str(room.get("created_by_discord_id") or "").strip()
    stored_room_password = str(release_settings.get("room_password") or "") if release_settings_has_row else ""
    room_port_raw = release_settings.get("room_port") if release_settings_has_row else room.get("room_port")
    room_port_text = str(room_port_raw or "").strip()
    only_creator_can_release = bool(release_settings.get("only_creator_can_release", False))

    return {
        "room_id_value": room_id_value,
        "current_sphere": current_sphere,
        "is_room_creator": is_room_creator,
        "only_creator_can_release": only_creator_can_release,
        "release_controls_locked": bool(only_creator_can_release and not is_room_creator),
        "room_port_value": room_port_text if room_port_text.isdigit() else "",
        "room_password_value": stored_room_password,
    }


# Error handling and shared template context.

@app.errorhandler(RequestEntityTooLarge)
def handle_request_entity_too_large(_error):
    return pages.render_dashboard(
        message="Upload is too large. Maximum total upload size is 400 MB.",
        tracker_link_value="",
        show_create_form=True,
    ), 413


@app.context_processor
def inject_template_context():
    return pages.inject_template_context()


@app.errorhandler(room_settings.RoomOptionsReadError)
def handle_room_options_read_error(_error):
    return "Room access could not be checked. Please try again later.", 503


# Entry point and Discord authentication.

@app.route("/")
def index():
    return pages.render_dashboard()


@app.route("/auth/login")
def login():
    if not config.DISCORD_CLIENT_ID:
        return "DISCORD_CLIENT_ID is missing. Please set it in env.txt, .env, or environment variables.", 500

    next_url = request.args.get("next", "/dashboard")
    if not pages.is_safe_relative_url(next_url):
        next_url = "/dashboard"

    state = token_urlsafe(24)
    session["oauth_state"] = state
    session["post_login_redirect"] = next_url

    params = {
        "client_id": config.DISCORD_CLIENT_ID,
        "redirect_uri": config.DISCORD_REDIRECT_URI,
        "response_type": "code",
        "scope": auth.get_oauth_scope(),
        "state": state,
        "prompt": "consent",
    }
    return redirect(f"{config.DISCORD_AUTH_URL}?{urlencode(params)}")


@app.route("/auth/callback")
def callback():
    error = request.args.get("error")
    if error:
        return f"Discord login error: {error}", 400

    code = request.args.get("code")
    if not code:
        return "No code received from Discord.", 400

    expected_state = session.pop("oauth_state", "")
    received_state = request.args.get("state", "")
    if not expected_state or expected_state != received_state:
        return "Invalid OAuth state.", 400

    if not config.DISCORD_CLIENT_ID or not config.DISCORD_CLIENT_SECRET:
        return "Discord client configuration is missing.", 500

    token_data = {
        "client_id": config.DISCORD_CLIENT_ID,
        "client_secret": config.DISCORD_CLIENT_SECRET,
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": config.DISCORD_REDIRECT_URI,
        "scope": auth.get_oauth_scope(),
    }
    token_headers = {"Content-Type": "application/x-www-form-urlencoded"}

    try:
        token_res = requests.post(config.DISCORD_TOKEN_URL, data=token_data, headers=token_headers, timeout=15)
    except requests.RequestException:
        logger.exception("Discord token request failed")
        return "Could not fetch Discord token.", 502
    if not token_res.ok:
        logger.warning(
            "Discord token request returned non-ok: status=%s body=%s",
            token_res.status_code,
            token_res.text,
        )
        return "Could not fetch Discord token.", 400

    access_token = token_res.json().get("access_token")
    if not access_token:
        return "No access token received.", 400

    try:
        user_res = requests.get(
            config.DISCORD_USER_URL,
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=15,
        )
    except requests.RequestException:
        logger.exception("Discord user request failed")
        return "Could not fetch Discord user data.", 502
    if not user_res.ok:
        logger.warning(
            "Discord user request returned non-ok: status=%s body=%s",
            user_res.status_code,
            user_res.text,
        )
        return "Could not fetch Discord user data.", 400

    user = user_res.json()

    # Check the identity returned by Discord, even when the session already has a user.
    maintenance = pages.get_active_maintenance_options(viewer_id=str(user.get("id") or "").strip())
    if maintenance is not None and not maintenance.get("is_superuser"):
        session.clear()
        return redirect(url_for("maintenance"))

    rooms.upsert_discord_user(user)

    session["user"] = {
        "id": user.get("id"),
        "username": user.get("username"),
        "global_name": user.get("global_name"),
        "avatar": user.get("avatar"),
    }
    session.permanent = True

    next_url = session.pop("post_login_redirect", "/dashboard")
    if not pages.is_safe_relative_url(next_url):
        next_url = "/dashboard"
    return redirect(next_url)


# Dashboard and room creation.

@app.route("/dashboard")
def dashboard():
    dashboard_message = str(session.pop(room_views.DASHBOARD_ROOM_MESSAGE_SESSION_KEY, "") or "").strip()
    return pages.render_dashboard(message=dashboard_message)


@app.route("/dashboard/followed-rooms")
def dashboard_followed_rooms():
    user = pages.get_user()
    if not user:
        return jsonify({"rooms": []})

    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return jsonify({"rooms": []})

    return jsonify({"rooms": room_followers.get_followed_rooms_for_user(user_id)})


@app.route("/dashboard/open", methods=["POST"])
def open_tracker_room():
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400
    raw_tracker_link = request.form.get("tracker_link", "").strip()
    tracker_link, error_message = checks.normalize_validate_and_check_tracker_url(
        raw_tracker_link,
        "tracker link",
    )
    if error_message:
        return pages.render_dashboard(message=error_message, tracker_link_value=raw_tracker_link)

    existing, visibility_error = _lookup_room_for_tracker_input(tracker_link)
    if visibility_error:
        return pages.render_dashboard(message=visibility_error, tracker_link_value=raw_tracker_link)
    if existing:
        room_status = str(existing.get("room_status") or "").strip().lower()
        if room_status in {"ready", "stale"}:
            return redirect(url_for("room_details", room_seed=existing["seed"]))
        if room_status in {"new", "generating", "done"}:
            return pages.render_dashboard(
                message="Room is not ready yet." if room_status != "done" else "This room is already completed.",
                tracker_link_value=tracker_link,
            )
        if room_status == "failed":
            return pages.render_dashboard(
                message="Room generation failed. Please upload the correct file for this tracker link.",
                tracker_link_value=tracker_link,
                show_create_form=True,
            )
        return pages.render_dashboard(tracker_link_value=tracker_link)

    user = pages.get_user()
    if not user:
        return pages.render_dashboard(
            message="Room not created. Please log in to create this Room",
            tracker_link_value=tracker_link,
        )

    user_id = str(user.get("id") or "").strip()
    if not rooms.can_user_create_room(user_id):
        return pages.render_dashboard(
            message=ROOM_CREATION_DENIED_MESSAGE,
            tracker_link_value=tracker_link,
        )

    return pages.render_dashboard(
        tracker_link_value=tracker_link,
        show_create_form=True,
    )


@app.route("/dashboard/create", methods=["POST"])
def create_tracker_room():
    content_length = int(request.content_length or 0)
    if content_length > room_uploads.MAX_UPLOAD_REQUEST_BYTES:
        return pages.render_dashboard(
            message="Upload is too large. Maximum total upload size is 400 MB.",
            tracker_link_value="",
            show_create_form=True,
        )
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400
    raw_tracker_link = request.form.get("tracker_link", "").strip()
    tracker_link, tracker_error = checks.normalize_validate_and_check_tracker_url(
        raw_tracker_link,
        "tracker link",
    )
    if tracker_error:
        return pages.render_dashboard(
            message=tracker_error,
            tracker_link_value=raw_tracker_link,
            show_create_form=True,
        )
    retry_failed_room_id = 0
    existing, visibility_error = _lookup_room_for_tracker_input(tracker_link)
    if visibility_error:
        return pages.render_dashboard(message=visibility_error, tracker_link_value=raw_tracker_link)
    if existing:
        room_status = str(existing.get("room_status") or "").strip().lower()
        if room_status in {"ready", "stale"}:
            return redirect(url_for("room_details", room_seed=existing["seed"]))
        if room_status in {"new", "generating", "done"}:
            return pages.render_dashboard(
                message="Room is not ready yet." if room_status != "done" else "This room is already completed.",
                tracker_link_value=tracker_link,
            )
        if room_status == "failed":
            retry_failed_room_id = int(existing.get("id") or 0)
            if retry_failed_room_id < 1:
                return pages.render_dashboard(
                    message="Room generation failed, but the room id could not be resolved.",
                    tracker_link_value=tracker_link,
                    show_create_form=True,
                )
        elif room_status:
            return pages.render_dashboard(tracker_link_value=tracker_link)
    user = pages.get_user()
    if not user:
        return pages.render_dashboard(
            message="Room not created. Please log in to create this Room",
            tracker_link_value=tracker_link,
        )
    created_by = str(user.get("id") or "").strip()
    if not created_by:
        return pages.render_dashboard(
            message="Room not created. Please log in to create this Room",
            tracker_link_value=tracker_link,
        )
    if retry_failed_room_id > 0 and not _get_failed_admin_room_for_user(created_by, retry_failed_room_id):
        return pages.render_dashboard(
            message="Failed room not found or no admin access.",
            tracker_link_value=tracker_link,
        )
    if retry_failed_room_id == 0 and not rooms.can_user_create_room(created_by):
        return pages.render_dashboard(
            message=ROOM_CREATION_DENIED_MESSAGE,
            tracker_link_value=tracker_link,
        )
    uploaded_room_file = request.files.get("room_file")
    try:
        archipelago_bytes = room_uploads.read_room_upload_bytes(uploaded_room_file)
    except ValueError as exc:
        return pages.render_dashboard(
            message=str(exc),
            tracker_link_value=tracker_link,
            show_create_form=True,
        )

    created_room_id = retry_failed_room_id
    if created_room_id < 1:
        display_name = str(user.get("global_name") or user.get("username") or "").strip()
        room_name_default = f"{display_name}'s Room" if display_name else None
        created_seed = rooms.create_tracker_link_entry(
            tracker_link=tracker_link,
            created_by_discord_id=created_by,
            room_name=room_name_default,
            room_status="new",
        )
        if not created_seed:
            return pages.render_dashboard(
                message="Room could not be created.",
                tracker_link_value=tracker_link,
                show_create_form=True,
            )
        created_room_id = rooms.get_room_id_by_seed(created_seed) or 0
        if created_room_id < 1:
            return pages.render_dashboard(
                message="Room was created, but the room id could not be resolved.",
                tracker_link_value=tracker_link,
            )
    try:
        def publish_upload():
            room_uploads.store_room_upload(ROOM_EXTRACTED_DATA_DIR, created_room_id, archipelago_bytes)

        if retry_failed_room_id > 0:
            upload_accepted = rooms.reset_failed_room_for_retry(created_room_id, publish_upload=publish_upload)
        else:
            upload_accepted = rooms.publish_new_room_upload(created_room_id, publish_upload)
    except (OSError, SQLAlchemyError):
        logger.exception("Failed to store uploaded room file for room_id=%s", created_room_id)
        if retry_failed_room_id == 0:
            try:
                rooms.mark_new_room_upload_failed(created_room_id, "The uploaded room file could not be stored.")
            except SQLAlchemyError:
                logger.exception("Could not record upload failure for room_id=%s", created_room_id)
        return pages.render_dashboard(
            message="Room was created, but the uploaded file could not be stored.",
            tracker_link_value=tracker_link,
        )
    if not upload_accepted:
        return pages.render_dashboard(
            message="Room state changed. The upload was not accepted. Please try again.",
            tracker_link_value=tracker_link,
            show_create_form=True,
        )
    return redirect(url_for("dashboard"))


@app.route("/dashboard/failed-room/create", methods=["POST"])
def create_failed_tracker_room():
    content_length = int(request.content_length or 0)
    if content_length > room_uploads.MAX_UPLOAD_REQUEST_BYTES:
        return pages.render_dashboard(
            message="Upload is too large. Maximum total upload size is 400 MB.",
            tracker_link_value="",
            show_create_form=True,
        )
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return pages.render_dashboard(message="Please log in to continue.")
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return pages.render_dashboard(message="Please log in to continue.")

    room_id_raw = (request.form.get("failed_room_id") or "").strip()
    room_id_value = int(room_id_raw) if room_id_raw.isdigit() else 0
    failed_room = _get_failed_admin_room_for_user(user_id, room_id_value)
    if not failed_room:
        return pages.render_dashboard(message="Failed room not found or no admin access.")

    raw_tracker_link = (request.form.get("tracker_link") or "").strip()
    tracker_link, tracker_error = checks.normalize_validate_and_check_tracker_url(
        raw_tracker_link,
        "tracker link",
    )
    if tracker_error:
        return pages.render_dashboard(
            message=tracker_error,
            tracker_link_value=raw_tracker_link,
            show_create_form=True,
        )

    _existing, visibility_error = _lookup_room_for_tracker_input(tracker_link, retry_room_id=room_id_value)
    if visibility_error:
        return pages.render_dashboard(message=visibility_error, tracker_link_value=raw_tracker_link)

    uploaded_room_file = request.files.get("room_file")
    try:
        archipelago_bytes = room_uploads.read_room_upload_bytes(uploaded_room_file)
    except ValueError as exc:
        return pages.render_dashboard(
            message=str(exc),
            tracker_link_value=tracker_link,
            show_create_form=True,
        )

    try:
        upload_accepted = rooms.reset_failed_room_for_retry_with_new_tracker_link(
            room_id_value,
            tracker_link,
            publish_upload=lambda: room_uploads.store_room_upload(
                ROOM_EXTRACTED_DATA_DIR, room_id_value, archipelago_bytes,
            ),
        )
    except (OSError, SQLAlchemyError):
        logger.exception("Failed to store retry upload file for failed room_id=%s", room_id_value)
        return pages.render_dashboard(
            message="The uploaded file could not be stored for retry.",
            tracker_link_value=tracker_link,
            show_create_form=True,
        )

    if not upload_accepted:
        return pages.render_dashboard(
            message="Room state changed. The upload was not accepted. Please try again.",
            tracker_link_value=tracker_link,
            show_create_form=True,
        )
    return redirect(url_for("dashboard"))


@app.route("/dashboard/failed-room/delete", methods=["POST"])
def delete_failed_tracker_room():
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return pages.render_dashboard(message="Please log in to continue.")
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return pages.render_dashboard(message="Please log in to continue.")

    room_id_raw = (request.form.get("failed_room_id") or "").strip()
    room_id_value = int(room_id_raw) if room_id_raw.isdigit() else 0
    failed_room = _get_failed_admin_room_for_user(user_id, room_id_value)
    if not failed_room:
        return pages.render_dashboard(message="Failed room not found or no admin access.")

    if not rooms.delete_failed_room_with_generation_data(room_id_value):
        return pages.render_dashboard(message="Failed room could not be deleted.")

    try:
        archipelago_path = ROOM_EXTRACTED_DATA_DIR / f"room_{room_id_value}.archipelago"
        if archipelago_path.exists():
            archipelago_path.unlink()
    except OSError:
        logger.warning("Failed to remove extracted room files for deleted room_id=%s", room_id_value, exc_info=True)

    return redirect(url_for("dashboard"))


# Room views, navigation and live updates.

@app.route("/room/<string:room_seed>")
def room_details(room_seed: str):
    viewer_id = pages.get_viewer_id()
    room = rooms.get_room_view_context(room_seed, viewer_id)
    if not room:
        return room_views.redirect_missing_room_to_dashboard(room_seed)
    if room_views.is_private_room_blocked(room):
        return room_views.redirect_private_room_to_dashboard()
    target_endpoint = room_views.resolve_default_room_endpoint(room)
    return room_views.redirect_with_query_params(target_endpoint, room_seed)


@app.route("/room/<string:room_seed>/all", methods=["GET", "POST"])
def room_user_all(room_seed: str):
    return room_views.render_room_view(room_seed, target_kind="user_all")


@app.route("/room/<string:room_seed>/collected", methods=["GET", "POST"])
def room_user_collected(room_seed: str):
    return room_views.render_room_view(room_seed, target_kind="user_collected")


@app.route("/room/<string:room_seed>/marked", methods=["GET", "POST"])
def room_user_marked(room_seed: str):
    return room_views.render_room_view(room_seed, target_kind="user_marked")


@app.route("/room/<string:room_seed>/admin/all", methods=["GET", "POST"])
def room_admin_all(room_seed: str):
    return room_views.render_room_view(room_seed, target_kind="admin_all")


@app.route("/room/<string:room_seed>/admin/marked", methods=["GET", "POST"])
def room_admin_marked(room_seed: str):
    return room_views.render_room_view(room_seed, target_kind="admin_marked")


@app.route("/room/<string:room_seed>/admin/collected", methods=["GET", "POST"])
def room_admin_collected(room_seed: str):
    return room_views.render_room_view(room_seed, target_kind="admin_collected")


@app.route("/room/<string:room_seed>/sphere/<int:sphere>/slot-counts")
def room_sphere_slot_counts(room_seed: str, sphere: int):
    viewer_id = pages.get_viewer_id()
    with performance.request_phase("load_room_context"):
        room = rooms.get_room_view_context(room_seed, viewer_id)
    if not room:
        return jsonify({"ok": False, "message": "Room not found."}), 404
    performance.set_request_room_id(int(room["id"]))
    if room_views.is_private_room_blocked(room):
        return jsonify({"ok": False, "message": room_views.PRIVATE_ROOM_DASHBOARD_MESSAGE}), 403
    if sphere < 1:
        return jsonify({"ok": False, "message": "Invalid sphere."}), 400

    admin_requested = config.to_bool(request.args.get("admin", "false"))
    is_admin_context = bool(admin_requested and room.get("is_admin"))
    progression_only = bool(is_admin_context and config.to_bool(request.args.get("progression", "false")))
    in_logic_only = bool(is_admin_context and config.to_bool(request.args.get("in_logic", "false")))

    if not is_admin_context:
        if room.get("user_summary_mode", "standard") in {"group_spheres", "hidden"}:
            return jsonify({"ok": False, "message": "Sphere details are not available."}), 403
        with performance.request_phase("load_room_metadata"):
            view_metadata = room_metadata.get_room_view_metadata(
                int(room["id"]),
                filter_mode="open",
                include_receivers=False,
                include_filter_options=False,
            )
        with performance.request_phase("calculate_auto_sphere"):
            auto_sphere_max = room_spheres.get_room_auto_sphere_max(
                int(room["id"]),
                minimal_sphere_shown=room.get("minimal_sphere_shown"),
                sphere_rows=view_metadata["sphere_rows"],
            )
        if auto_sphere_max is None or int(sphere) > int(auto_sphere_max):
            return jsonify({"ok": False, "message": "Sphere is not available."}), 403

    with performance.request_phase("load_sphere_slot_counts"):
        rows = room_spheres.get_open_slot_counts_for_sphere(
            int(room["id"]),
            int(sphere),
            progression_only=progression_only,
            in_logic_only=in_logic_only,
        )
    performance.set_request_workload_metric("result_row_count", len(rows))
    total_open = 0
    for row in rows:
        raw_open_checks = row.get("open_checks")
        if isinstance(raw_open_checks, int):
            total_open += raw_open_checks
        elif isinstance(raw_open_checks, str) and raw_open_checks.isdigit():
            total_open += int(raw_open_checks)
    return jsonify(
        {
            "ok": True,
            "sphere": int(sphere),
            "rows": rows,
            "total_open": total_open,
        }
    )


@app.route("/room/<string:room_seed>/<path:unknown_path>", methods=["GET"])
def room_unknown_path(room_seed: str, unknown_path: str):
    viewer_id = pages.get_viewer_id()
    room = rooms.get_room_view_context(room_seed, viewer_id)
    if not room:
        return room_views.redirect_missing_room_to_dashboard(room_seed)
    if room_views.is_private_room_blocked(room):
        return room_views.redirect_private_room_to_dashboard()
    target_endpoint = room_views.resolve_default_room_endpoint(room)
    return room_views.redirect_with_query_params(target_endpoint, room_seed)


@app.route("/room/<string:room_seed>/refresh-status")
def room_refresh_status(room_seed: str):
    viewer_id = ""
    user = pages.get_user()
    if user:
        viewer_id = str(user.get("id") or "").strip()

    with performance.request_phase("load_room_context"):
        try:
            with room_live_updates.strict_reads():
                room = rooms.get_room_view_context(room_seed, viewer_id)
        except Exception:
            logger.warning("Could not load live room context.", exc_info=True)
            return jsonify({"ok": False}), 503
    if not room:
        return jsonify({"ok": False, "message": "Room not found."}), 404
    performance.set_request_room_id(int(room["id"]))
    if room_views.is_private_room_blocked(room):
        return jsonify({"ok": False, "message": room_views.PRIVATE_ROOM_DASHBOARD_MESSAGE}), 403

    view = request.args.get("view", "")
    if view and view not in room_live_updates.VIEW_KINDS:
        return jsonify({"ok": False}), 400
    if view.startswith("admin_") and not room.get("is_admin"):
        return jsonify({"ok": False}), 403

    with performance.request_phase("load_room_metadata"):
        update_state = room_views.get_room_update_state_with_repair(room)
    if not bool(update_state.get("read_ok")) or not bool(update_state.get("has_row")):
        return jsonify({"ok": False, "message": "Could not load room refresh status."}), 503
    last_update_value = update_state.get("last_update")
    last_update_iso = ""
    if isinstance(last_update_value, datetime):
        last_update_iso = str(last_update_value.isoformat())

    return jsonify(
        {
            "ok": True,
            "request_pending": bool(update_state.get("request_pending")),
            "last_update_iso": last_update_iso,
            "view_revision": str(update_state.get("view_revision", 0)),
            "context_key": room_live_updates.context_key(room, viewer_id),
        }
    )


@app.route("/room/<string:room_seed>/refresh", methods=["POST"])
def room_request_refresh(room_seed: str):
    if not pages.validate_csrf_token(request.headers.get("X-CSRF-Token", "")):
        return jsonify({"ok": False, "message": "Invalid CSRF token.", "reload_required": True}), 400
    try:
        with room_live_updates.strict_reads():
            room = rooms.get_room_view_context(room_seed, pages.get_viewer_id())
    except Exception:
        logger.warning("Could not load live room context.", exc_info=True)
        return jsonify({"ok": False}), 503
    if not room:
        return jsonify({"ok": False}), 404
    if room_views.is_private_room_blocked(room):
        return jsonify({"ok": False}), 403
    performance.set_request_room_id(int(room["id"]))
    if not room_sync.request_location_sync(int(room["id"]), str(room.get("tracker_link") or "")):
        return jsonify({"ok": False}), 503
    return jsonify({"ok": True, "request_pending": True})


@app.route("/room/<string:room_seed>/live-data", methods=["POST"])
def room_live_data(room_seed: str):
    try:
        with room_live_updates.strict_reads():
            return room_views.build_room_live_data_response(room_seed)
    except Exception:
        logger.warning("Could not load live room data.", exc_info=True)
        return jsonify({"ok": False, "message": "Could not load room data."}), 503


# Room administration pages.

@app.route("/manage_room/<string:room_seed>")
def manage_room(room_seed: str):
    user = pages.get_user()
    if not user:
        return redirect(url_for("dashboard"))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("dashboard"))

    with performance.request_phase("load_room_context"):
        room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return redirect(url_for("dashboard"))
    performance.set_request_room_id(int(room["id"]))

    is_room_creator = user_id == str(room.get("created_by_discord_id") or "").strip()
    with performance.request_phase("load_room_metadata"):
        sphere_state = room_spheres.get_room_sphere_state(int(room["id"]))
    current_sphere = sphere_state.get("current_sphere")
    max_sphere = sphere_state.get("max_sphere")
    minimal_sphere_options: list[int] = []
    minimal_sphere_selected: int | None = None
    if current_sphere is not None and max_sphere is not None and max_sphere >= current_sphere:
        minimal_sphere_options = list(range(int(current_sphere), int(max_sphere) + 1))
        stored_minimal_sphere = room.get("minimal_sphere_shown")
        if stored_minimal_sphere is None:
            minimal_sphere_selected = int(current_sphere)
        else:
            minimal_sphere_selected = max(int(stored_minimal_sphere), int(current_sphere))
            minimal_sphere_selected = min(minimal_sphere_selected, int(max_sphere))

    return render_template(
        "manage_room.html",
        room=room,
        manage_section="general",
        room_admin_followers=[],
        is_room_creator=is_room_creator,
        minimal_sphere_options=minimal_sphere_options,
        minimal_sphere_selected=minimal_sphere_selected,
    )


@app.route("/manage_room/<string:room_seed>/admins")
def manage_room_admins(room_seed: str):
    user = pages.get_user()
    if not user:
        return redirect(url_for("dashboard"))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("dashboard"))

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return redirect(url_for("dashboard"))

    return render_template(
        "manage_room.html",
        room=room,
        manage_section="admins",
        room_admin_followers=room_followers.get_room_follower_admin_entries(int(room["id"])),
    )


@app.route("/manage_room/<string:room_seed>/claims")
def manage_room_claims(room_seed: str):
    user = pages.get_user()
    if not user:
        return redirect(url_for("dashboard"))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("dashboard"))

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return redirect(url_for("dashboard"))

    room_id = int(room["id"])
    admin_claim_rows = room_claims.get_admin_room_slot_claims_for_user(user_id)
    own_claims_for_room: list[dict] = []
    own_claims_for_room_index: dict[str, dict] = {}
    admin_claims_for_room: list[dict] = []
    admin_claims_for_room_index: dict[str, dict] = {}
    for claim in admin_claim_rows:
        claim_room_id = int(claim["room_id"])
        if claim_room_id != room_id:
            continue

        claim_discord_id = str(claim.get("claim_discord_id") or "").strip()
        is_own_claim = claim_discord_id == user_id
        if is_own_claim:
            room_group = own_claims_for_room_index.get(claim_discord_id)
        else:
            room_group = admin_claims_for_room_index.get(claim_discord_id)
        if room_group is None:
            room_group = {
                "room_id": claim_room_id,
                "room_name": str(claim.get("room_name") or ""),
                "claim_discord_id": claim_discord_id,
                "claim_username": str(claim.get("claim_username") or ""),
                "slots": [],
            }
            if is_own_claim:
                own_claims_for_room_index[claim_discord_id] = room_group
                own_claims_for_room.append(room_group)
            else:
                admin_claims_for_room_index[claim_discord_id] = room_group
                admin_claims_for_room.append(room_group)

        slotname_value = str(claim.get("slotname") or "").strip()
        if slotname_value:
            room_group["slots"].append(slotname_value)

    for room_group in [*own_claims_for_room, *admin_claims_for_room]:
        room_group["slots"] = sorted(
            room_group["slots"],
            key=lambda value: (str(value).casefold(), str(value)),
        )
    own_claims_for_room.sort(
        key=lambda claim: (
            str(claim.get("claim_username") or "").casefold(),
            str(claim.get("claim_username") or ""),
            str(claim.get("claim_discord_id") or ""),
        )
    )
    admin_claims_for_room.sort(
        key=lambda claim: (
            str(claim.get("claim_username") or "").casefold(),
            str(claim.get("claim_username") or ""),
            str(claim.get("claim_discord_id") or ""),
        )
    )

    return render_template(
        "manage_room.html",
        room=room,
        manage_section="claims",
        room_admin_followers=[],
        own_claims_for_room=own_claims_for_room,
        admin_claims_for_room=admin_claims_for_room,
    )


@app.route("/manage_room/<string:room_seed>/roundup", methods=["GET", "POST"])
def manage_room_roundup(room_seed: str):
    user = pages.get_user()
    if not user:
        return redirect(url_for("dashboard"))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("dashboard"))

    with performance.request_phase("load_room_context"):
        room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return redirect(url_for("dashboard"))

    selected_room_id = int(room["id"])
    performance.set_request_room_id(selected_room_id)
    selected_room_name = str(room.get("room_name_display") or "").strip()
    sphere_min_raw = ""
    sphere_max_raw = ""
    sphere_logic = "disabled"
    ping_format_raw = ""
    sort_by = "discord_name"
    show_slot_check_counts = False
    if request.method == "POST":
        if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
            return "Invalid CSRF token.", 400
        sphere_min_raw = request.form.get("sphere_min", "")
        sphere_max_raw = request.form.get("sphere_max", "")
        logic_mode = (request.form.get("sphere_logic") or "").strip().lower()
        if logic_mode in {"selected_range", "all_spheres"}:
            sphere_logic = logic_mode
        ping_format_raw = (request.form.get("ping_format") or "").strip().lower()
        if request.form.get("sort_by") == "open_checks":
            sort_by = "open_checks"
        show_slot_check_counts = request.form.get("show_slot_check_counts") == "1"

    with performance.request_phase("load_room_metadata"):
        sphere_state = room_spheres.get_room_sphere_state(selected_room_id)
    try:
        sphere_range = room_roundup.resolve_roundup_sphere_range(sphere_state, sphere_min_raw, sphere_max_raw)
    except ValueError:
        return "Invalid sphere filter.", 400
    sphere_min_value = sphere_range["sphere_min_value"]
    sphere_max_value = sphere_range["sphere_max_value"]

    ping_format = (
        ping_format_raw
        if ping_format_raw in {"none", "grouped", "per_slot", "per_slot_grouped"}
        else "per_slot_grouped"
    )
    with performance.request_phase("load_room_metadata"):
        roundup_data = room_roundup.get_roundup_data(
            selected_room_id,
            sphere_min_value,
            sphere_max_value,
            sphere_logic=sphere_logic,
        )
    roundup_output_text = room_roundup.format_roundup_text(
        roundup_data, sphere_min_value, sphere_max_value,
        ping_format=ping_format, show_slot_check_counts=show_slot_check_counts,
        sphere_logic=sphere_logic, sort_by=sort_by,
    )

    return render_template(
        "manage_room.html",
        room=room,
        manage_section="roundup",
        room_admin_followers=[],
        selected_room_name=selected_room_name,
        **sphere_range,
        sphere_logic=sphere_logic,
        ping_format=ping_format,
        sort_by=sort_by,
        show_slot_check_counts=show_slot_check_counts,
        roundup_output_text=roundup_output_text,
    )


@app.route("/manage_room/<string:room_seed>/release", methods=["GET", "POST"])
def manage_room_release(room_seed: str):
    user = pages.get_user()
    if not user:
        return redirect(url_for("dashboard"))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("dashboard"))

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return redirect(url_for("dashboard"))

    release_context = _build_manage_room_release_context(room, user_id)
    room_id_value_raw = release_context["room_id_value"]
    room_id_value = int(room_id_value_raw) if isinstance(room_id_value_raw, int) else 0
    current_sphere_raw = release_context["current_sphere"]
    current_sphere: int | None = int(current_sphere_raw) if isinstance(current_sphere_raw, int) else None
    is_room_creator = bool(release_context["is_room_creator"])
    only_creator_can_release = bool(release_context["only_creator_can_release"])
    release_controls_locked = bool(release_context["release_controls_locked"])
    room_port_value = str(release_context["room_port_value"])
    room_password_value = str(release_context["room_password_value"])
    release_message = (request.args.get("release_message") or "").strip()
    release_field_errors: dict[str, str] = {}

    if request.method == "POST":
        if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
            return "Invalid CSRF token.", 400

        release_action = (request.form.get("release_action") or "").strip()
        if release_controls_locked:
            message = "Only the room creator can change release settings or release checks."
            return redirect(url_for("manage_room_release", room_seed=room_seed, release_message=message))

        submitted_only_creator_can_release = only_creator_can_release
        if is_room_creator:
            submitted_only_creator_can_release = config.to_bool(
                request.form.get("only_creator_can_release", "false")
            )

        room_port_value = (request.form.get("room_port") or "").strip()
        room_port_int, room_port_error = _parse_release_room_port(room_port_value)
        if room_port_error:
            release_field_errors["room_port"] = room_port_error

        submitted_room_password = (request.form.get("room_password") or "").strip()
        room_password_value = submitted_room_password

        if release_field_errors:
            return _render_manage_room_release(
                room=room,
                release_message="",
                release_field_errors=release_field_errors,
                current_sphere=current_sphere,
                room_port_value=room_port_value,
                room_password_value=room_password_value,
                only_creator_can_release=submitted_only_creator_can_release,
                release_controls_locked=False,
                is_room_creator=is_room_creator,
            )

        confirmed_sphere = None
        if release_action == RELEASE_SPHERE:
            confirmed_sphere = request.form.get("confirmed_sphere", type=int)
            if confirmed_sphere is None or confirmed_sphere < 0 or confirmed_sphere != current_sphere:
                message = "No release queued. Please check the active sphere and confirm again."
                return redirect(url_for("manage_room_release", room_seed=room_seed, release_message=message))

        save_ok = room_releases.save_room_release_settings(
            room_id_value,
            str(room.get("tracker_link") or ""),
            room_port_int,
            submitted_room_password or None,
            submitted_only_creator_can_release,
        )
        if not save_ok:
            message = "Release settings could not be saved."
            return redirect(url_for("manage_room_release", room_seed=room_seed, release_message=message))

        message = "Release settings saved."
        if release_action in {RELEASE_FILLERS, RELEASE_SPHERE} and room_port_int is not None:
            connection_result = room_releases.validate_release_connection(
                room_id_value,
                str(room.get("tracker_link") or ""),
                room_port_int,
                user_id,
                submitted_room_password,
            )
            if connection_result == "host_check_failed":
                message = "The tracker host could not be checked. Please try again later."
            elif connection_result == "room_unreachable":
                message = "The room is not reachable or the port was wrong."
            elif connection_result == "password_invalid":
                message = "The connection was not possible. One of the passwords is incorrect."
            elif connection_result == "room_size_mismatch":
                message = "Could not verify the room's player count. Check the port before trying again."
            elif connection_result != "ok":
                message = "Could not verify the room. Please try again later."
            else:
                queued = room_releases.request_confirmed_release(room_id_value, user_id, confirmed_sphere)
                if queued:
                    message = f"{queued} {'item' if queued == 1 else 'items'} queued for release."
                else:
                    message = "No release queued. Please review the current selection and confirm again."
        return redirect(url_for("manage_room_release", room_seed=room_seed, release_message=message))

    return _render_manage_room_release(
        room=room,
        release_message=release_message,
        release_field_errors=release_field_errors,
        current_sphere=current_sphere,
        room_port_value=room_port_value,
        room_password_value=room_password_value,
        only_creator_can_release=only_creator_can_release,
        release_controls_locked=release_controls_locked,
        is_room_creator=is_room_creator,
    )


# Check marking and review actions.

@app.route("/room/<string:room_seed>/mark-filler", methods=["POST"])
def mark_room_row_filler(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if room_views.is_private_room_blocked(room):
        return "Room not found.", 404
    admin_user_view = (request.form.get("admin_user_view", "") or "").strip() == "1"
    if room.get("is_admin") and not admin_user_view:
        return "This action is currently only available for non-admin users.", 403

    row_id_raw = (request.form.get("row_id") or "").strip()
    row_id = int(row_id_raw) if row_id_raw.isdigit() else 0
    mark_status = (request.form.get("mark_status") or "Filler").strip()
    ok, message = room_fillers.mark_masterdata_row_filler_for_user(
        user_id, int(room["id"]), row_id, mark_status=mark_status,
    )
    if not ok:
        return message, 400

    return "", 204


@app.route("/room/<string:room_seed>/admin-mark-filler", methods=["POST"])
def admin_mark_room_row_filler(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if not room.get("is_admin"):
        return "Only room admins can use this action.", 403

    row_id_raw = (request.form.get("row_id") or "").strip()
    row_id = int(row_id_raw) if row_id_raw.isdigit() else 0
    mark_status = (request.form.get("mark_status") or "Filler").strip()
    ok, message = room_fillers.mark_masterdata_row_filler_for_admin(int(room["id"]), row_id, mark_status=mark_status)
    if not ok:
        return message, 400

    return "", 204


@app.route("/room/<string:room_seed>/return-marked-filler", methods=["POST"])
def return_room_marked_filler(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if room_views.is_private_room_blocked(room):
        return "Room not found.", 404

    row_id_raw = (request.form.get("row_id") or "").strip()
    row_id = int(row_id_raw) if row_id_raw.isdigit() else 0
    ok, message = room_fillers.return_marked_filler_for_user(user_id, int(room["id"]), row_id)
    if not ok:
        return message, 400

    return "", 204


@app.route("/room/<string:room_seed>/admin-review-filler", methods=["POST"])
def admin_review_room_row_filler(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if not room.get("is_admin"):
        return "Only room admins can use this action.", 403

    row_id_raw = (request.form.get("row_id") or "").strip()
    row_id = int(row_id_raw) if row_id_raw.isdigit() else 0
    decision = (request.form.get("decision") or "").strip().lower()
    ok, message = room_fillers.review_pending_admin_filler(int(room["id"]), row_id, decision)
    if not ok:
        return message, 400

    return "", 204


# Room settings, admin membership and claim synchronization.

@app.route("/manage_room/<string:room_seed>/rename", methods=["POST"])
def manage_room_rename(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    with performance.request_phase("load_room_context"):
        room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if not room.get("is_admin"):
        return "Only room admins can rename this room.", 403
    performance.set_request_room_id(int(room["id"]))

    new_room_name = (request.form.get("room_name") or "").strip()
    if len(new_room_name) > 64:
        new_room_name = new_room_name[:64]
    room_name_value = new_room_name or None
    user_summary_mode = request.form.get("user_summary_mode")
    if user_summary_mode is not None:
        user_summary_mode = user_summary_mode.strip().lower()
        if user_summary_mode not in room_spheres.USER_SUMMARY_MODES:
            return "Invalid user summary mode.", 400
    in_logic_visibility = request.form.get("in_logic_visibility")
    if in_logic_visibility is not None and in_logic_visibility not in room_settings.IN_LOGIC_VISIBILITY_MODES:
        return "Invalid In Logic visibility.", 400
    room_visibility = request.form.get("room_visibility")
    is_link_only: bool | None = None
    if room_visibility is not None:
        room_visibility = room_visibility.strip().lower()
        if room_visibility not in room_settings.ROOM_VISIBILITY_MODES:
            return "Invalid room visibility.", 400
        is_private = room_visibility == "private"
        is_link_only = room_visibility == "link_only"
    else:
        is_private = config.to_bool(request.form.get("is_private", "false"))
    minimal_sphere_raw = (request.form.get("minimal_sphere_shown") or "").strip()
    minimal_sphere_shown_value: int | None = None
    with performance.request_phase("load_room_metadata"):
        sphere_state = room_spheres.get_room_sphere_state(int(room["id"]))
    current_sphere = sphere_state.get("current_sphere")
    max_sphere = sphere_state.get("max_sphere")
    if minimal_sphere_raw.isdigit() and current_sphere is not None and max_sphere is not None:
        minimal_sphere_shown_value = int(minimal_sphere_raw)
        minimal_sphere_shown_value = max(minimal_sphere_shown_value, int(current_sphere))
        minimal_sphere_shown_value = min(minimal_sphere_shown_value, int(max_sphere))
    show_column_progression = config.to_bool(request.form.get("show_column_progression", "false"))
    show_column_receiver = config.to_bool(request.form.get("show_column_receiver", "false"))
    show_column_item = config.to_bool(request.form.get("show_column_item", "false"))

    if not room_settings.rename_room_name(
        room_seed,
        room_name_value,
        minimal_sphere_shown_value=minimal_sphere_shown_value,
        show_column_progression=show_column_progression,
        show_column_receiver=show_column_receiver,
        show_column_item=show_column_item,
        is_private=is_private,
        is_link_only=is_link_only,
        user_summary_mode=user_summary_mode,
        in_logic_visibility=in_logic_visibility,
    ):
        return "Room not found.", 404

    return redirect(url_for("manage_room", room_seed=room_seed))

@app.route("/manage_room/<string:room_seed>/delete", methods=["POST"])
def manage_room_delete(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if user_id != str(room.get("created_by_discord_id") or "").strip():
        return "Only the room creator can delete this room.", 403

    if not rooms.request_room_delete_for_creator(room_seed, user_id):
        return "Room could not be marked for deletion.", 400

    return redirect(url_for("dashboard"))


@app.route("/manage_room/<string:room_seed>/admin-role", methods=["POST"])
def manage_room_admin_role(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if not room.get("is_admin"):
        return "Only room admins can use this action.", 403

    target_discord_id = (request.form.get("target_discord_id") or "").strip()
    make_admin = (request.form.get("make_admin") or "").strip() == "1"
    room_followers.set_room_follower_admin_state(
        user_id,
        int(room["id"]),
        target_discord_id,
        make_admin,
    )
    return redirect(url_for("manage_room_admins", room_seed=room_seed))


@app.route("/manage_room/<string:room_seed>/claims/admin-slot-claim/delete", methods=["POST"])
def manage_room_claims_admin_delete_slot_claim(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    user_id = str((user or {}).get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return "Only room admins can use this action.", 403

    claim_discord_id = (request.form.get("claim_discord_id") or "").strip()
    slotname = (request.form.get("slotname") or "").strip()
    room_claims.delete_slot_claim_for_admin_room(user_id, int(room["id"]), claim_discord_id, slotname)
    return redirect(url_for("manage_room_claims", room_seed=room_seed))


@app.route("/manage_room/<string:room_seed>/claims/admin-slot-claim/delete-room", methods=["POST"])
def manage_room_claims_admin_delete_room_slot_claims(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    user_id = str((user or {}).get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return "Only room admins can use this action.", 403

    claim_discord_id = (request.form.get("claim_discord_id") or "").strip()
    room_claims.delete_all_slot_claims_for_admin_room(user_id, int(room["id"]), claim_discord_id)
    return redirect(url_for("manage_room_claims", room_seed=room_seed))


@app.route("/manage_room/<string:room_seed>/claims/sync-cheesy", methods=["POST"])
def manage_room_claims_sync_cheesy(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return redirect(url_for("dashboard"))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("dashboard"))

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return redirect(url_for("dashboard"))

    submitted = room_sync.request_cheesy_claim_sync(int(room["id"]), str(room.get("tracker_link") or ""))
    if request.accept_mimetypes.best == "application/json":
        return jsonify(ok=submitted), 200 if submitted else 503
    destination = {"admins": "manage_room_admins", "roundup": "manage_room_roundup"}.get(
        request.form.get("section"), "manage_room_claims",
    )
    return redirect(url_for(destination, room_seed=room_seed))


def _get_room_for_cheesy_sync_request(room_seed: str):
    user = pages.get_user()
    if not user:
        return None, "", "not_logged_in"
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return None, "", "not_logged_in"

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return None, user_id, "not_found"
    return room, user_id, ""


@app.route("/room/<string:room_seed>/claim/sync-cheesy", methods=["POST"])
def room_claim_sync_cheesy(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    room, _user_id, error = _get_room_for_cheesy_sync_request(room_seed)
    if error == "not_logged_in":
        return redirect(url_for("login", next=url_for("room_claim", room_seed=room_seed)))
    if not room:
        return "Room not found.", 404

    submitted = room_sync.request_cheesy_claim_sync(int(room["id"]), str(room.get("tracker_link") or ""))
    if request.accept_mimetypes.best == "application/json":
        return jsonify(ok=submitted), 200 if submitted else 503
    return redirect(url_for("room_claim", room_seed=room_seed))


@app.route("/room/<string:room_seed>/claim/cheesy-sync-status")
def room_claim_cheesy_sync_status(room_seed: str):
    room, _user_id, error = _get_room_for_cheesy_sync_request(room_seed)
    if error == "not_logged_in":
        return jsonify({"ok": False, "message": "Not logged in."}), 401
    if not room:
        return jsonify({"ok": False, "message": "Room not found."}), 404

    return _cheesy_status_response(int(room["id"]))


def _cheesy_status_response(room_id: int, *, submitted: bool = False):
    state = room_sync.get_room_cheesy_sync_state(room_id)
    if not state.get("read_ok", True):
        return jsonify(ok=False), 503
    if submitted:
        state["submitted"] = True
    return jsonify(ok=True, **state)


@app.route("/manage_room/<string:room_seed>/claims/cheesy-sync-status", methods=["GET", "POST"])
def manage_room_claims_cheesy_sync_status(room_seed: str):
    user = pages.get_user()
    if not user:
        return jsonify({"ok": False, "message": "Not logged in."}), 401
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return jsonify({"ok": False, "message": "Not logged in."}), 401

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room or not room.get("is_admin"):
        return jsonify({"ok": False, "message": "Room not found."}), 404

    if request.method == "POST":
        if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
            return jsonify(ok=False), 400
        submitted = room_sync.request_cheesy_on_admin_open(int(room["id"]))
        return _cheesy_status_response(int(room["id"]), submitted=submitted)
    return _cheesy_status_response(int(room["id"]))


# Follows and slot claims.

@app.route("/room/<string:room_seed>/follow", methods=["POST"])
def toggle_follow_room(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return "Please log in.", 403
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return "Please log in.", 403

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404
    if room_views.is_private_room_blocked(room):
        return "Room not found.", 404
    if room.get("is_admin"):
        return redirect(url_for("room_details", room_seed=room_seed))

    room_followers.toggle_room_follow_state(int(room["id"]), user_id)
    return redirect(url_for("room_details", room_seed=room_seed))


@app.route("/room/<string:room_seed>/claim", methods=["GET", "POST"])
def room_claim(room_seed: str):
    user = pages.get_user()
    if not user:
        return redirect(url_for("login", next=url_for("room_claim", room_seed=room_seed)))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("login", next=url_for("room_claim", room_seed=room_seed)))

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return room_views.redirect_missing_room_to_dashboard(room_seed)
    if room_views.is_private_room_blocked(room):
        return room_views.redirect_private_room_to_dashboard()

    room_id = int(room["id"])
    claim_message = ""
    if request.method == "POST":
        if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
            return "Invalid CSRF token.", 400
        slotname = (request.form.get("slotname") or "").strip()
        ok, claim_message = room_claims.claim_slot_for_user(user_id, room_id, slotname)
        if ok:
            return redirect(url_for("room_claim", room_seed=room_seed))

    slot_entries = room_claims.get_room_claim_slot_entries(room_id)
    own_slots: list[str] = []
    other_slots: list[dict] = []
    for slot_entry in slot_entries:
        slotname_value = str(slot_entry.get("slotname") or "").strip()
        if not slotname_value:
            continue
        claimed_by = str(slot_entry.get("claimed_by_discord_id") or "").strip()
        if claimed_by == user_id:
            own_slots.append(slotname_value)
            continue
        other_slots.append(
            {
                "slotname": slotname_value,
                "claimed_by_discord_id": claimed_by,
                "claim_username": str(slot_entry.get("claim_username") or "").strip(),
                "is_claimed": bool(claimed_by),
            }
        )
    own_slots = sorted(set(own_slots), key=lambda value: (value.casefold(), value))
    other_slots.sort(key=lambda entry: (str(entry.get("slotname") or "").casefold(), str(entry.get("slotname") or "")))

    return render_template(
        "room_claim.html",
        room=room,
        own_slots=own_slots,
        other_slots=other_slots,
        claim_message=claim_message,
    )


@app.route("/room/<string:room_seed>/claim/delete", methods=["POST"])
def room_claim_delete(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    if not user:
        return redirect(url_for("login", next=url_for("room_claim", room_seed=room_seed)))
    user_id = str(user.get("id") or "").strip()
    if not user_id:
        return redirect(url_for("login", next=url_for("room_claim", room_seed=room_seed)))

    room = rooms.get_room_view_context(room_seed, user_id)
    if not room:
        return "Room not found.", 404

    slotname = (request.form.get("slotname") or "").strip()
    room_claims.delete_slot_claim_for_user(user_id, int(room["id"]), slotname)
    return redirect(url_for("room_claim", room_seed=room_seed))


@app.route("/room/<string:room_seed>/claim-slots", methods=["POST"])
def claim_room_slots(room_seed: str):
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400
    return redirect(url_for("room_claim", room_seed=room_seed))


# User settings and claim removal.

@app.route("/settings")
@auth.login_required
def settings():
    user = pages.get_user()
    user_id = str((user or {}).get("id") or "").strip()
    settings_username = str((user or {}).get("global_name") or (user or {}).get("username") or "").strip()

    raw_claims = room_claims.get_slot_claims_for_user(user_id)
    claims_by_room: list[dict] = []
    claims_by_room_index: dict[int, dict] = {}
    for claim in raw_claims:
        room_id = int(claim["room_id"])
        room_group = claims_by_room_index.get(room_id)
        if room_group is None:
            room_group = {
                "room_id": room_id,
                "room_name": str(claim.get("room_name") or ""),
                "slots": [],
            }
            claims_by_room_index[room_id] = room_group
            claims_by_room.append(room_group)

        slotname_value = str(claim.get("slotname") or "").strip()
        if slotname_value:
            room_group["slots"].append(slotname_value)

    return render_template(
        "settings.html",
        claims_by_room=claims_by_room,
        settings_username=settings_username,
        settings_message=(request.args.get("settings_message") or "").strip(),
    )


@app.route("/settings/slot-claim/delete", methods=["POST"])
@auth.login_required
def settings_delete_slot_claim():
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    user_id = str((user or {}).get("id") or "").strip()
    room_id_raw = (request.form.get("room_id") or "").strip()
    slotname = (request.form.get("slotname") or "").strip()

    room_id = int(room_id_raw) if room_id_raw.isdigit() else 0
    deleted = room_claims.delete_slot_claim_for_user(user_id, room_id, slotname)
    if not deleted:
        return redirect(
            url_for("settings", room_id=room_id if room_id > 0 else None, settings_message="Slot could not be deleted.")
        )
    return redirect(url_for("settings", room_id=room_id if room_id > 0 else None))


@app.route("/settings/slot-claim/delete-room", methods=["POST"])
@auth.login_required
def settings_delete_room_slot_claims():
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400

    user = pages.get_user()
    user_id = str((user or {}).get("id") or "").strip()
    room_id_raw = (request.form.get("room_id") or "").strip()
    room_id = int(room_id_raw) if room_id_raw.isdigit() else 0

    deleted_count = room_claims.delete_all_slot_claims_for_user_room(user_id, room_id)
    if deleted_count <= 0:
        return redirect(
            url_for("settings", room_id=room_id if room_id > 0 else None, settings_message="No room slots could be deleted.")
        )
    return redirect(url_for("settings", room_id=room_id if room_id > 0 else None))


# Informational pages and logout.

@app.route("/help")
def help_page():
    return render_template("help.html")


@app.route("/maintenance")
def maintenance():
    maintenance_options = pages.get_active_maintenance_options() or {}
    return render_template("maintenance.html", maintenance=maintenance_options)


@app.route("/auth/logout", methods=["POST"])
def logout():
    if not pages.validate_csrf_token(request.form.get("csrf_token", "")):
        return "Invalid CSRF token.", 400
    session.clear()
    return redirect(url_for("dashboard"))


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="[%(levelname)s] - %(message)s",
    )
    app.run(debug=config.FLASK_DEBUG)

