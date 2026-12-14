"""Runtime configuration and application database setup."""

import os
from pathlib import Path

from dotenv import load_dotenv

from .database import Database, database_url
from .migrations import assert_current, upgrade_database
from .security import validate_security
from .storage import storage_options

ROOT = Path(__file__).resolve().parent.parent


def settings(overrides=None):
    load_dotenv()
    environment = os.getenv("AXIOM_ENV", "development").lower()
    config = {
        "AXIOM_ENV": environment,
        "AXIOM_TRUSTED_HOSTS": tuple(value.strip().lower() for value in
                                     os.getenv("AXIOM_TRUSTED_HOSTS", "").split(",") if value.strip()),
        "SECRET_KEY": os.getenv("SECRET_KEY"),
        "AXIOM_CREDENTIAL_KEY": os.getenv("AXIOM_CREDENTIAL_KEY", ""),
        "GOOGLE_REDIRECT_URI": os.getenv("GOOGLE_REDIRECT_URI", ""),
        "GOOGLE_CLIENT_ID": os.getenv("GOOGLE_CLIENT_ID", ""),
        "GOOGLE_CLIENT_SECRET": os.getenv("GOOGLE_CLIENT_SECRET", ""),
        "DATABASE_URL": os.getenv("DATABASE_URL", ""),
        "DB_POOL_SIZE": int(os.getenv("DB_POOL_SIZE", "5")),
        "DB_MAX_OVERFLOW": int(os.getenv("DB_MAX_OVERFLOW", "2")),
        "DB_POOL_TIMEOUT": int(os.getenv("DB_POOL_TIMEOUT", "15")),
        "AXIOM_TUTOR_CONCURRENCY": int(os.getenv("AXIOM_TUTOR_CONCURRENCY", "8")),
        "AXIOM_PROVIDER_EVENTS": os.getenv("AXIOM_PROVIDER_EVENTS", "1") == "1",
        "AXIOM_TUTOR_QUEUE_SIZE": int(os.getenv("AXIOM_TUTOR_QUEUE_SIZE", "16")),
        "AXIOM_TUTOR_QUEUE_WAIT_SECONDS": float(os.getenv("AXIOM_TUTOR_QUEUE_WAIT_SECONDS", "5")),
        "AXIOM_UPLOAD_CONCURRENCY": int(os.getenv("AXIOM_UPLOAD_CONCURRENCY", "8")),
        "AXIOM_INGESTION_MAX_JOBS": int(os.getenv("AXIOM_INGESTION_MAX_JOBS", "128")),
        "AXIOM_INGESTION_MAX_ACCOUNT_JOBS": int(os.getenv("AXIOM_INGESTION_MAX_ACCOUNT_JOBS", "4")),
        "AXIOM_INGESTION_MAX_BYTES": int(os.getenv("AXIOM_INGESTION_MAX_BYTES", str(1024 ** 3))),
        "AXIOM_LOGIN_NETWORK_BURST": int(os.getenv("AXIOM_LOGIN_NETWORK_BURST", "120")),
        "AXIOM_LOGIN_ACCOUNT_BURST": int(os.getenv("AXIOM_LOGIN_ACCOUNT_BURST", "10")),
        "AXIOM_SIGNUP_NETWORK_BURST": int(os.getenv("AXIOM_SIGNUP_NETWORK_BURST", "30")),
        "AXIOM_OAUTH_NETWORK_BURST": int(os.getenv("AXIOM_OAUTH_NETWORK_BURST", "60")),
        "AXIOM_PASSWORD_BURST": int(os.getenv("AXIOM_PASSWORD_BURST", "6")),
        "AXIOM_TUTOR_REQUEST_BURST": int(os.getenv("AXIOM_TUTOR_REQUEST_BURST", "24")),
        "AXIOM_SOURCE_REQUEST_BURST": int(os.getenv("AXIOM_SOURCE_REQUEST_BURST", "12")),
        "UPLOAD_FOLDER": os.getenv("AXIOM_UPLOAD_DIR") or str(ROOT / "uploads"),
        "AVATAR_FOLDER": os.getenv("AXIOM_AVATAR_DIR") or str(ROOT / "static" / "avatars"),
        "AXIOM_S3_AVATARS": os.getenv("AXIOM_S3_AVATARS") == "1",
        "MAX_CONTENT_LENGTH": 32 * 1024 * 1024,
        "TESTING": False,
        **storage_options(),
    }
    config.update(overrides or {})
    if config["TESTING"] and "AXIOM_ENV" not in (overrides or {}):
        config["AXIOM_ENV"] = "test"
    if not config["SECRET_KEY"] and config["AXIOM_ENV"] != "production":
        config["SECRET_KEY"] = os.urandom(32).hex()
    validate_security(config)
    return config


def open_database(config, *, prepare_uploads=True):
    url = database_url(config["DATABASE_URL"], ROOT / "instance" / "axiom.db")
    if config["AXIOM_ENV"] == "production" and not config["TESTING"]:
        if url.get_backend_name() != "postgresql" or url.query.get("sslmode") != "verify-full":
            raise RuntimeError("Production requires PostgreSQL with sslmode=verify-full")
    database = Database(url, pool_size=config["DB_POOL_SIZE"],
                        max_overflow=config["DB_MAX_OVERFLOW"], pool_timeout=config["DB_POOL_TIMEOUT"])
    try:
        if config["TESTING"]:
            upgrade_database(database.engine)
        else:
            assert_current(database.engine)
        if prepare_uploads:
            Path(config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)
    except BaseException:
        database.close()
        raise
    return database
