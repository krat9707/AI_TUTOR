"""Application factory. Importing Axiom's domain package does not initialize a web server."""

import os
from pathlib import Path


def create_app(config=None):
    from dotenv import load_dotenv
    from flask import Flask, jsonify

    from .database import Database, database_url
    from .markdown import render_session_markdown
    from .migrations import assert_current, upgrade_database
    from .security import configure_security
    from .services.errors import ServiceError
    from .web_db import db
    from .routes import account, documents, pages, sessions, study, youtube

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
        DATABASE_URL=os.getenv("DATABASE_URL", ""),
        DB_POOL_SIZE=int(os.getenv("DB_POOL_SIZE", "5")),
        DB_MAX_OVERFLOW=int(os.getenv("DB_MAX_OVERFLOW", "2")),
        DB_POOL_TIMEOUT=int(os.getenv("DB_POOL_TIMEOUT", "15")),
        AXIOM_TUTOR_CONCURRENCY=int(os.getenv("AXIOM_TUTOR_CONCURRENCY", "8")),
        UPLOAD_FOLDER=os.getenv("AXIOM_UPLOAD_DIR") or str(root / "uploads"),
        AVATAR_FOLDER=str(root / "static" / "avatars"),
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,
    )
    if config:
        app.config.update(config)
    if app.config["AXIOM_ENV"] == "production" and not (config or {}).get("SECRET_KEY"):
        app.config["SECRET_KEY"] = os.getenv("SECRET_KEY") or None
    if app.config["TESTING"] and not (config or {}).get("AXIOM_ENV"):
        app.config["AXIOM_ENV"] = "test"
    configure_security(app)

    @app.errorhandler(ServiceError)
    def service_error(error):
        return jsonify(error.payload()), error.status

    # Retain the existing fixture/config override while transitioning away from Flask-SQLAlchemy.
    url = database_url(app.config.get("SQLALCHEMY_DATABASE_URI") or app.config["DATABASE_URL"], root / "instance" / "axiom.db")
    if app.config["AXIOM_ENV"] == "production" and not app.config["TESTING"]:
        if url.get_backend_name() != "postgresql" or url.query.get("sslmode") != "verify-full":
            raise RuntimeError("Production requires PostgreSQL with sslmode=verify-full")
    database = Database(url, pool_size=app.config["DB_POOL_SIZE"],
                        max_overflow=app.config["DB_MAX_OVERFLOW"], pool_timeout=app.config["DB_POOL_TIMEOUT"])
    try:
        if app.config["TESTING"]:
            # Only isolated tests may initialize their temporary fixture on app construction.
            upgrade_database(database.engine)
        else:
            assert_current(database.engine)
        os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)
        db.init_app(app, database)
        app.add_template_filter(render_session_markdown, "session_markdown")
        for module in (pages, account, sessions, documents, youtube, study):
            module.register_routes(app)
    except BaseException:
        database.close()
        raise
    return app
