"""SQLite models and the additive migration used when opening an existing database."""

import uuid
from datetime import UTC, datetime

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text

from .ai.providers import DEFAULT_MODEL_ID

db = SQLAlchemy()


def utc_now():
    # SQLite stores these existing DateTime columns as naive UTC.
    return datetime.now(UTC).replace(tzinfo=None)


class User(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    uid         = db.Column(db.String(36), unique=True, default=lambda: str(uuid.uuid4()))
    username    = db.Column(db.String(80),  unique=True, nullable=False)
    email       = db.Column(db.String(120), unique=True, nullable=False)
    password    = db.Column(db.String(256), nullable=False)
    google_id   = db.Column(db.String(100), unique=True, nullable=True)
    full_name   = db.Column(db.String(120), default="")
    avatar_seed = db.Column(db.String(40),  default="")
    avatar_url  = db.Column(db.String(200), default="")  # relative path e.g. avatars/uid.jpg
    pref_model_id = db.Column(db.String(40), default=DEFAULT_MODEL_ID)
    supadata_key = db.Column(db.String(200), default="")
    created_at  = db.Column(db.DateTime,    default=utc_now)
    sessions    = db.relationship("StudySession", backref="user", lazy=True,
                                  cascade="all, delete-orphan")


class StudySession(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    sid           = db.Column(db.String(36), unique=True, default=lambda: str(uuid.uuid4()))
    user_id       = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    topic         = db.Column(db.String(200), default="")
    category      = db.Column(db.String(80),  default="")
    knowledge_lvl = db.Column(db.String(80),  default="")
    learning_goal = db.Column(db.Text,        default="")
    time_avail    = db.Column(db.String(120), default="")
    style         = db.Column(db.String(80),  default="")
    provider      = db.Column(db.String(40),  default="groq")
    model         = db.Column(db.String(80),  default="")
    analysis      = db.Column(db.Text,        default="")
    roadmap       = db.Column(db.Text,        default="")
    resources     = db.Column(db.Text,        default="")
    summary       = db.Column(db.Text,        default="")   # auto-generated summary
    notes         = db.Column(db.Text,        default="")   # AI study notes
    youtube_url   = db.Column(db.String(500), default="")   # YouTube link if any
    youtube_id      = db.Column(db.String(20),  default="")   # extracted video ID
    transcript_json  = db.Column(db.Text,        default="")   # raw timestamped chunks JSON
    chapters_json    = db.Column(db.Text,        default="")   # YouTube chapters JSON
    video_title      = db.Column(db.String(300), default="")   # real video title from YT
    pdf_filename  = db.Column(db.String(300), default="")   # stored PDF filename
    raw_text      = db.Column(db.Text,        default="")   # pasted text content
    content_type  = db.Column(db.String(40),  default="topic")  # topic, chat, pdf, text, audio, youtube
    embed_key         = db.Column(db.String(64),  default="")   # sha256 of source bytes (stable cache key)
    annotations_json  = db.Column(db.Text, default="[]")  # PDF highlight annotations JSON
    key_concepts_json = db.Column(db.Text, default="")   # AI-extracted key concepts JSON
    created_at    = db.Column(db.DateTime,    default=utc_now)
    interactions  = db.relationship("Interaction", backref="study_session", lazy=True,
                                    cascade="all, delete-orphan")


class Interaction(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    session_id  = db.Column(db.Integer, db.ForeignKey("study_session.id"), nullable=False)
    kind        = db.Column(db.String(40), default="chat")
    question    = db.Column(db.Text,  default="")
    answer      = db.Column(db.Text,  default="")
    thread_id   = db.Column(db.String(36), default="")
    thread_name = db.Column(db.String(200), default="New Chat")
    created_at  = db.Column(db.DateTime, default=utc_now)


def migrate_schema():
    """Add any new model columns that are missing from the existing SQLite DB."""
    db.create_all()
    inspector = inspect(db.engine)
    models = [User, StudySession, Interaction]
    with db.engine.connect() as conn:
        for model in models:
            tname = model.__tablename__
            try:
                existing = {c["name"] for c in inspector.get_columns(tname)}
            except Exception:
                continue
            for col in model.__table__.columns:
                if col.name in existing:
                    continue
                ctype = col.type.compile(dialect=db.engine.dialect)
                default_sql = ""
                if col.default is not None and col.default.is_scalar:
                    val = col.default.arg
                    if isinstance(val, str):
                        default_sql = f" DEFAULT '{val.replace(chr(39), chr(39)*2)}'"
                    elif isinstance(val, (int, float)):
                        default_sql = f" DEFAULT {val}"
                sql = f'ALTER TABLE "{tname}" ADD COLUMN "{col.name}" {ctype}{default_sql}'
                try:
                    conn.execute(text(sql))
                    conn.commit()
                    print(f"[migrate] + {tname}.{col.name}")
                except Exception as ex:
                    print(f"[migrate] skip {tname}.{col.name}: {ex}")
