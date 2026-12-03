from functools import wraps

from flask import redirect, request, url_for

from features.core.pages import get_user


def get_oauth_scope() -> str:
    return "identify"


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not get_user():
            next_url = request.full_path if request.query_string else request.path
            return redirect(url_for("login", next=next_url))
        return view(*args, **kwargs)

    return wrapped
