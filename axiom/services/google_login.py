"""Google authorization code sign-in and account lookup."""

import base64
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlencode

import requests
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from ..models import OAuthAttempt, User, utc_now
from .auth_sessions import token_digest


@dataclass(frozen=True)
class GoogleSettings:
    client_id: str
    secret: str
    redirect_uri: str

    @property
    def configured(self):
        return bool(self.client_id and self.secret)

    @classmethod
    def from_config(cls, config, origin):
        uri = config["GOOGLE_REDIRECT_URI"].strip() or origin.rstrip("/") + "/auth/google/callback"
        return cls(config["GOOGLE_CLIENT_ID"], config["GOOGLE_CLIENT_SECRET"], uri)


def authorization_url(db, settings, login_state):
    previous = token_digest(login_state.get("oauth_state"))
    if previous:
        db.execute(delete(OAuthAttempt).where(OAuthAttempt.digest == previous))
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    db.add(OAuthAttempt(digest=token_digest(state), verifier=verifier, expires_at=utc_now() + timedelta(minutes=10)))
    db.commit()
    login_state.pop("oauth_verifier", None)
    login_state["oauth_state"] = state
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "client_id": settings.client_id, "redirect_uri": settings.redirect_uri, "response_type": "code",
        "scope": "openid email profile", "state": state, "code_challenge": challenge,
        "code_challenge_method": "S256", "access_type": "online",
    }
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)


def consume_callback(db, login_state, query):
    login_state.pop("oauth_verifier", None)
    expected = login_state.pop("oauth_state", "")
    digest = token_digest(expected)
    if not digest:
        return None
    row = db.execute(delete(OAuthAttempt).where(OAuthAttempt.digest == digest)
                     .returning(OAuthAttempt.verifier, OAuthAttempt.expires_at)).one_or_none()
    db.commit()
    received = query.get("state", "")
    code = query.get("code", "")
    if (row is None or row.expires_at <= utc_now() or not received
            or not hmac.compare_digest(received.encode(), expected.encode())
            or query.get("error") or not code or len(code) > 4096):
        return None
    return code, row.verifier


def fetch_identity(settings, code, verifier):
    if not settings.configured:
        return None
    try:
        token = requests.post("https://oauth2.googleapis.com/token", data={
            "code": code, "client_id": settings.client_id, "client_secret": settings.secret,
            "redirect_uri": settings.redirect_uri, "grant_type": "authorization_code",
            "code_verifier": verifier,
        }, timeout=10, allow_redirects=False)
        data = token.json() if token.status_code == 200 else None
        access_token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(access_token, str) or not access_token:
            return None
        info = requests.get("https://www.googleapis.com/oauth2/v3/userinfo",
                            headers={"Authorization": f"Bearer {access_token}"},
                            timeout=10, allow_redirects=False)
        data = info.json() if info.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None
    if not isinstance(data, dict) or data.get("email_verified") is not True:
        return None
    google_id = data.get("sub")
    email = data.get("email")
    if not isinstance(google_id, str) or not 1 <= len(google_id) <= 100 or not isinstance(email, str):
        return None
    email = email.strip().lower()
    base, _, domain = email.partition("@")
    if not base or not domain or len(email) > 120:
        return None
    full_name = data.get("name", "")
    return google_id, email, full_name[:120] if isinstance(full_name, str) else ""


def resolve_account(db, identity):
    google_id, email, full_name = identity
    base = email.split("@", 1)[0]
    for attempt in range(3):
        existing = db.scalar(select(User).where(User.google_id == google_id))
        if existing:
            return existing.id
        # An existing password account requires a separate, authenticated linking flow.
        if db.scalar(select(User.id).where(User.email == email)) is not None:
            return None
        username = base[:80]
        if attempt or db.scalar(select(User.id).where(User.username == username)) is not None:
            username = f"{base[:67]}-{uuid.uuid4().hex[:12]}"
        user = User(username=username, email=email, password="", google_id=google_id,
                    full_name=full_name, avatar_seed=str(uuid.uuid4()))
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
        else:
            return user.id
    return None
