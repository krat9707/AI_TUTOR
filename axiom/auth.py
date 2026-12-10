"""Current user and session ownership checks shared by page and API routes."""

from functools import wraps

from flask import jsonify, session

from .models import StudySession, User, db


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
    user = db.session.get(User, uid) if type(uid) is int and uid > 0 else None
    if user is None:
        session.clear()
    return user


def owned_session(sid):
    return StudySession.query.filter_by(sid=sid, user_id=current_user().id).first_or_404()
