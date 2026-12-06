"""Application setup for the Axiom study platform."""

import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask

from .markdown import render_session_markdown
from .models import db, migrate_schema
from .routes import account, chat, documents, pages, sessions, study, youtube


def create_app(config=None):
    load_dotenv()
    root = Path(__file__).resolve().parent.parent
    app = Flask("app", root_path=str(root), instance_path=str(root / "instance"))
    app.config.from_mapping(
        SECRET_KEY=os.getenv("SECRET_KEY", os.urandom(32).hex()),
        GOOGLE_CLIENT_ID=os.getenv("GOOGLE_CLIENT_ID", ""),
        GOOGLE_CLIENT_SECRET=os.getenv("GOOGLE_CLIENT_SECRET", ""),
        SQLALCHEMY_DATABASE_URI="sqlite:///axiom.db",
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        UPLOAD_FOLDER="./uploads",
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,
    )
    if config:
        app.config.update(config)

    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
    db.init_app(app)
    app.add_template_filter(render_session_markdown, "session_markdown")
    app.extensions["study_handlers"] = {}
    for module in (pages, account, sessions, chat, documents, youtube, study):
        module.register_routes(app)
    with app.app_context():
        migrate_schema()
    return app
