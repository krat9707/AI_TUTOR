"""Application setup for the Axiom study platform."""

import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask

from .markdown import render_session_markdown
from .models import db, migrate_schema
from .security import configure_security
from .routes import account, chat, documents, pages, sessions, study, youtube


def create_app(config=None):
    load_dotenv()
    root = Path(__file__).resolve().parent.parent
    app = Flask("app", root_path=str(root), instance_path=str(root / "instance"))
    environment = os.getenv("AXIOM_ENV", "development").lower()
    app.config.from_mapping(
        AXIOM_ENV=environment,
        AXIOM_TRUSTED_HOSTS=tuple(h.strip().lower() for h in os.getenv("AXIOM_TRUSTED_HOSTS", "").split(",") if h.strip()),
        SECRET_KEY=os.getenv("SECRET_KEY") or (None if environment == "production" else os.urandom(32).hex()),
        GOOGLE_REDIRECT_URI=os.getenv("GOOGLE_REDIRECT_URI", ""),
        GOOGLE_CLIENT_ID=os.getenv("GOOGLE_CLIENT_ID", ""),
        GOOGLE_CLIENT_SECRET=os.getenv("GOOGLE_CLIENT_SECRET", ""),
        SQLALCHEMY_DATABASE_URI="sqlite:///axiom.db",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        UPLOAD_FOLDER="./uploads",
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,
    )
    if config:
        app.config.update(config)

    if app.config["AXIOM_ENV"] == "production" and not (config or {}).get("SECRET_KEY"):
        app.config["SECRET_KEY"] = os.getenv("SECRET_KEY") or None
    if app.config["TESTING"] and not (config or {}).get("AXIOM_ENV"):
        app.config["AXIOM_ENV"] = "test"
    configure_security(app)
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    db.init_app(app)
    app.add_template_filter(render_session_markdown, "session_markdown")
    for module in (pages, account, sessions, chat, documents, youtube, study):
        module.register_routes(app)
    with app.app_context():
        migrate_schema()
    return app
