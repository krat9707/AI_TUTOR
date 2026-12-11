"""Current user and session ownership checks shared by page and API routes."""

from functools import wraps

from flask import abort, jsonify, session

from .services.accounts import account_from_session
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
    return account_from_session(db.session, session)


def owned_session(sid):
    user = current_user()
    if user is None:
        abort(401)
    return get_owned(db.session, user.id, sid)
