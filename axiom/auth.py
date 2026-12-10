"""Current user and session ownership checks shared by page and API routes."""

from functools import wraps

from flask import abort, jsonify, session

from .services.accounts import lookup_account
from .services.sessions import get_owned
from .web_db import db


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if current_user() is None:
            return jsonify({"error": "Not authenticated"}), 401
        return f(*args, **kwargs)
    return decorated


def current_user():
    uid = session.get("user_id")
    if uid is None:
        return None
    user = lookup_account(db.session, uid)
    if user is None:
        session.clear()
    return user


def owned_session(sid):
    user = current_user()
    if user is None:
        abort(401)
    return get_owned(db.session, user.id, sid)
