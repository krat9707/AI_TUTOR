"""Current user and session ownership checks shared by page and API routes."""

from functools import wraps

from flask import jsonify, session

from .models import StudySession, User, db


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return jsonify({"error": "Not authenticated"}), 401
        return f(*args, **kwargs)
    return decorated


def current_user():
    uid = session.get("user_id")
    return db.session.get(User, uid) if uid else None


def owned_session(sid):
    return StudySession.query.filter_by(sid=sid, user_id=current_user().id).first_or_404()
