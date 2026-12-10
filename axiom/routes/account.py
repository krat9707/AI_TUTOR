"""Sign-in, profile and provider preferences."""

import base64
import hashlib
import hmac
import os
import secrets
import uuid
from urllib.parse import urlencode

from flask import current_app, jsonify, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from ..ai.providers import available_models, get_doc_models, get_model
from ..auth import current_user, login_required
from ..models import Interaction, StudySession, User, db


def get_google_redirect_uri() -> str:
    redirect_uri = current_app.config.get("GOOGLE_REDIRECT_URI", "").strip()
    if redirect_uri:
        return redirect_uri
    if request.host_url:
        return request.host_url.rstrip("/") + "/auth/google/callback"
    return "http://localhost:5000/auth/google/callback"


def api_register():
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data"}), 400
    username  = data.get("username", "").strip()
    email     = data.get("email", "").strip().lower()
    password  = data.get("password", "")
    full_name = data.get("full_name", "").strip()
    if not all([username, email, password]):
        return jsonify({"error": "All fields required"}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters"}), 400
    if User.query.filter_by(username=username).first():
        return jsonify({"error": "Username already taken"}), 409
    if User.query.filter_by(email=email).first():
        return jsonify({"error": "Email already registered"}), 409
    u = User(username=username, email=email,
             password=generate_password_hash(password),
             full_name=full_name,
             avatar_seed=str(uuid.uuid4()))
    db.session.add(u)
    db.session.commit()
    session.clear()
    session.permanent = True
    session["user_id"] = u.id
    return jsonify({"ok": True, "redirect": "/dashboard"})


def api_login():
    data = request.get_json()
    identifier = data.get("identifier", "").strip()
    password   = data.get("password", "")
    u = (User.query.filter_by(username=identifier).first() or
         User.query.filter_by(email=identifier).first())
    if not u:
        return jsonify({"error": "Invalid credentials"}), 401
    if not u.password:
        return jsonify({"error": "This account uses Google sign-in. Please click 'Continue with Google'."}), 401
    if not check_password_hash(u.password, password):
        return jsonify({"error": "Invalid credentials"}), 401
    session.clear()
    session.permanent = True
    session["user_id"] = u.id
    return jsonify({"ok": True, "redirect": "/dashboard"})


def api_logout():
    session.clear()
    return jsonify({"ok": True, "redirect": "/"})


def google_login():
    if not current_app.config["GOOGLE_CLIENT_ID"]:
        return "Google OAuth is not configured.", 500
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state
    verifier = secrets.token_urlsafe(64)
    session["oauth_verifier"] = verifier
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    redirect_uri = get_google_redirect_uri()
    params = {
        "client_id":     current_app.config["GOOGLE_CLIENT_ID"],
        "redirect_uri":  redirect_uri,
        "response_type": "code",
        "scope":         "openid email profile",
        "state":         state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type":   "online",
    }
    return redirect("https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params))


def google_callback():
    import requests as req
    redirect_uri = get_google_redirect_uri()

    # ── CSRF guard ─────────────────────────────────────────────────────────────
    received = request.args.get("state", "")
    expected = session.pop("oauth_state", "")
    verifier = session.pop("oauth_verifier", "")
    if not received or not expected or not verifier or not hmac.compare_digest(received.encode(), expected.encode()):
        return redirect(url_for("login_page"))

    error = request.args.get("error")
    if error:
        return redirect(url_for("login_page"))

    code = request.args.get("code")
    if not code:
        return redirect(url_for("login_page"))

    # ── Exchange code for tokens ────────────────────────────────────────────────
    token_resp = req.post("https://oauth2.googleapis.com/token", data={
        "code":          code,
        "client_id":     current_app.config["GOOGLE_CLIENT_ID"],
        "client_secret": current_app.config["GOOGLE_CLIENT_SECRET"],
        "redirect_uri":  redirect_uri,
        "grant_type":    "authorization_code",
        "code_verifier": verifier,
    }, timeout=10)
    if not token_resp.ok:
        return redirect(url_for("login_page"))
    access_token = token_resp.json().get("access_token")
    if not access_token:
        return redirect(url_for("login_page"))

    # ── Fetch Google user info ─────────────────────────────────────────────────
    info_resp = req.get("https://www.googleapis.com/oauth2/v3/userinfo",
                        headers={"Authorization": f"Bearer {access_token}"}, timeout=10)
    if not info_resp.ok:
        return redirect(url_for("login_page"))
    ginfo     = info_resp.json()
    google_id = ginfo.get("sub")
    email     = (ginfo.get("email") or "").lower()
    full_name = ginfo.get("name", "")

    if not google_id or not email or ginfo.get("email_verified") is not True:
        return redirect(url_for("login_page"))

    # ── Find or create user ────────────────────────────────────────────────────
    u = User.query.filter_by(google_id=google_id).first()
    if not u:
        # Email equality is not proof of control of an existing Axiom account.
        if User.query.filter_by(email=email).first():
            return redirect(url_for("login_page"))
        else:
            # Create a new account
            base = email.split("@")[0]
            username = base
            counter  = 1
            while User.query.filter_by(username=username).first():
                username = f"{base}{counter}"
                counter += 1
            u = User(
                username    = username,
                email       = email,
                password    = "",
                google_id   = google_id,
                full_name   = full_name,
                avatar_seed = str(uuid.uuid4()),
            )
            db.session.add(u)
        db.session.commit()

    session.clear()
    session.permanent = True
    session["user_id"] = u.id
    return redirect(url_for("dashboard"))


@login_required
def api_update_profile():
    u = current_user()
    data = request.get_json()
    full_name = data.get("full_name", "").strip()
    if full_name:
        u.full_name = full_name
    new_pw = data.get("new_password", "").strip()
    if new_pw:
        if len(new_pw) < 6:
            return jsonify({"error": "Password too short"}), 400
        current_pw = data.get("current_password", "")
        if not check_password_hash(u.password, current_pw):
            return jsonify({"error": "Current password incorrect"}), 401
        u.password = generate_password_hash(new_pw)
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_upload_avatar():
    u = current_user()
    if "avatar" not in request.files:
        return jsonify({"error": "No file provided"}), 400
    f = request.files["avatar"]
    if not f.filename:
        return jsonify({"error": "No file selected"}), 400
    ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
    if ext not in {"jpg", "jpeg", "png", "gif", "webp"}:
        return jsonify({"error": "Only JPG, PNG, GIF, WEBP allowed"}), 400
    avatars_dir = os.path.join(current_app.root_path, "static", "avatars")
    os.makedirs(avatars_dir, exist_ok=True)
    filename = secure_filename(f"{u.uid}.{ext}")
    # Remove any previous avatar file for this user (different extension)
    for old in os.listdir(avatars_dir):
        if old.startswith(f"{u.uid}.") and old != filename:
            try:
                os.remove(os.path.join(avatars_dir, old))
            except OSError:
                pass
    f.save(os.path.join(avatars_dir, filename))
    u.avatar_url = f"avatars/{filename}"
    db.session.commit()
    return jsonify({"ok": True, "avatar_url": u.avatar_url})


@login_required
def api_supadata_key():
    u = current_user()
    data = request.get_json() or {}
    key = data.get("key", "").strip()
    if not key:
        return jsonify({"ok": False, "error": "Key cannot be empty"}), 400

    u.supadata_key = key
    db.session.commit()
    return jsonify({"ok": True})


@login_required
def api_user_stats():
    u = current_user()
    total_s = StudySession.query.filter_by(user_id=u.id).count()
    total_i = (db.session.query(Interaction)
               .join(StudySession)
               .filter(StudySession.user_id == u.id).count())
    recent = (StudySession.query.filter_by(user_id=u.id)
              .order_by(StudySession.created_at.desc()).limit(3).all())
    return jsonify({
        "total_sessions":     total_s,
        "total_interactions": total_i,
        "recent": [{"sid": s.sid, "topic": s.topic,
                    "category": s.category,
                    "content_type": s.content_type,
                    "date": s.created_at.strftime("%b %d")} for s in recent],
    })


def api_doc_models():
    """Models suitable for document RAG (large context, strong comprehension)."""
    return jsonify({"ok": True, "models": get_doc_models()})


@login_required
def api_set_model():
    """Save the user's preferred model selection."""
    u    = current_user()
    data = request.get_json() or {}
    mid  = data.get("model_id", "").strip()
    m    = get_model(mid)
    if not m:
        return jsonify({"ok": False, "error": "Unknown model"}), 400
    u.pref_model_id = m["id"]
    # Persist the global model change for existing sessions so that every
    # replica observes it. Creation-time overrides remain until the next switch.
    StudySession.query.filter_by(user_id=u.id).update({"provider": m["provider"], "model": m["model"]})
    db.session.commit()

    return jsonify({"ok": True, "model_id": m["id"], "label": m["label"]})


@login_required
def api_list_models():
    """Return all models with availability status."""
    return jsonify({"ok": True, "models": available_models()})


def register_routes(app):
    app.add_url_rule("/api/auth/register", view_func=api_register, methods=["POST"])
    app.add_url_rule("/api/auth/login", view_func=api_login, methods=["POST"])
    app.add_url_rule("/api/auth/logout", view_func=api_logout, methods=["POST"])
    app.add_url_rule("/auth/google", view_func=google_login)
    app.add_url_rule("/auth/google/callback", view_func=google_callback)
    app.add_url_rule("/api/auth/update_profile", view_func=api_update_profile, methods=["POST"])
    app.add_url_rule("/api/auth/upload_avatar", view_func=api_upload_avatar, methods=["POST"])
    app.add_url_rule("/api/user/supadata_key", view_func=api_supadata_key, methods=["POST"])
    app.add_url_rule("/api/user/stats", view_func=api_user_stats, methods=["GET"])
    app.add_url_rule("/api/doc-models", view_func=api_doc_models, methods=["GET"])
    app.add_url_rule("/api/user/model", view_func=api_set_model, methods=["POST"])
    app.add_url_rule("/api/user/models", view_func=api_list_models, methods=["GET"])
