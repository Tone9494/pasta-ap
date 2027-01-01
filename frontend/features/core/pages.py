import hmac

from flask import render_template, session
from sqlalchemy import text

from features.core import room_followers
from database.db import session_scope


def is_safe_relative_url(target: str) -> bool:
    if not target:
        return False
    from urllib.parse import urlparse

    parsed = urlparse(target)
    return parsed.scheme == "" and parsed.netloc == "" and target.startswith("/")


def get_user():
    return session.get("user")


def get_viewer_id() -> str:
    user = get_user()
    return str((user or {}).get("id") or "").strip()


def get_csrf_token() -> str:
    token = session.get("csrf_token", "")
    if not token:
        from secrets import token_urlsafe

        token = token_urlsafe(32)
        session["csrf_token"] = token
    return token


def validate_csrf_token(submitted_token: str) -> bool:
    session_token = session.get("csrf_token", "")
    return bool(session_token) and hmac.compare_digest(submitted_token or "", session_token)


def inject_template_context():
    return {"current_user": get_user(), "csrf_token": get_csrf_token()}


def get_active_maintenance_options(*, viewer_id: str = "") -> dict[str, object] | None:
    with session_scope() as db_session:
        rows = db_session.execute(
            text(
                """
                SELECT maintenance_finish_time, maintenance_reason, superuser
                FROM website_options
                WHERE maintenance = TRUE
                LIMIT 2
                """
            )
        ).mappings().all()

    if not rows:
        return None

    # An ambiguous maintenance configuration must never grant access at random.
    row = rows[0]
    superuser = (row.get("superuser") or "").strip()
    return {
        "is_superuser": len(rows) == 1 and bool(superuser) and viewer_id == superuser,
        "maintenance_finish_time": row.get("maintenance_finish_time"),
        "maintenance_reason": (row.get("maintenance_reason") or "").strip(),
    }


def render_dashboard(
    message: str = "",
    tracker_link_value: str = "",
    show_create_form: bool = False,
    master_room_link_value: str = "",
    room_password_value: str = "",
):
    user = get_user()
    followed_rooms: list[dict] = []
    if user:
        followed_rooms = room_followers.get_followed_rooms_for_user(str(user.get("id") or ""))
    return render_template(
        "protected.html",
        message=message,
        tracker_link_value=tracker_link_value,
        show_create_form=show_create_form,
        master_room_link_value=master_room_link_value,
        room_password_value=room_password_value,
        followed_rooms=followed_rooms,
    )
