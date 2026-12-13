"""Shared authentication state for web replicas."""

import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import delete, select

from ..models import AuthSession, OAuthAttempt, User, utc_now
from ..security import SESSION_LIFETIME_SECONDS


def token_digest(token):
    if isinstance(token, str) and len(token) == 43:
        return hashlib.sha256(token.encode()).hexdigest()
    return None


def account_from_session(db, state):
    user_id = state.get("user_id")
    if user_id is None:
        return None
    digest = token_digest(state.get("auth_token"))
    if type(user_id) is int and digest:
        user = db.scalar(select(User).join(AuthSession, User.id == AuthSession.user_id)
                         .where(User.id == user_id, AuthSession.digest == digest, AuthSession.expires_at > utc_now()))
        if user is not None:
            return user
    state.clear()
    return None


def revoke(db, state):
    digest = token_digest(state.get("auth_token"))
    user_id = state.get("user_id")
    if digest and type(user_id) is int:
        db.execute(delete(AuthSession).where(AuthSession.digest == digest, AuthSession.user_id == user_id))
    attempt = token_digest(state.get("oauth_state"))
    if attempt:
        db.execute(delete(OAuthAttempt).where(OAuthAttempt.digest == attempt))
    state.clear()


def issue(db, state, user_id):
    revoke(db, state)
    token = secrets.token_urlsafe(32)
    expires = utc_now() + timedelta(seconds=SESSION_LIFETIME_SECONDS)
    db.add(AuthSession(digest=token_digest(token), user_id=user_id, expires_at=expires))
    state.update(_permanent=True, user_id=user_id, auth_token=token)


def rotate_after_password_change(db, state, user_id):
    db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
    # The Profile form can keep using the CSRF token of this browser after rotation.
    csrf = state.get("csrf_token")
    state.pop("auth_token", None)
    issue(db, state, user_id)
    if csrf:
        state["csrf_token"] = csrf


def prune_expired(database, limit=500):
    removed = 0
    with database.transaction() as db:
        for model in (AuthSession, OAuthAttempt):
            expired = model.expires_at <= utc_now()
            oldest = select(model.digest).where(expired).order_by(model.expires_at, model.digest).limit(limit)
            if db.get_bind().dialect.name == "postgresql":
                oldest = oldest.with_for_update(skip_locked=True)
            removed += db.execute(delete(model).where(model.digest.in_(oldest), expired)).rowcount
    return removed
