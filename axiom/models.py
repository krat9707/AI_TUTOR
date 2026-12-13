"""Framework-independent ORM models for existing Axiom data."""

import uuid
from datetime import UTC, datetime

from sqlalchemy import Column, DateTime, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import relationship

from .ai.providers import DEFAULT_MODEL_ID

from .database import Base


def utc_now():
    # SQLite stores these existing DateTime columns as naive UTC.
    return datetime.now(UTC).replace(tzinfo=None)


class User(Base):
    __tablename__ = "user"
    id          = Column(Integer, primary_key=True)
    uid         = Column(String(36), unique=True, default=lambda: str(uuid.uuid4()))
    username    = Column(String(80),  unique=True, nullable=False)
    email       = Column(String(120), unique=True, nullable=False)
    password    = Column(String(256), nullable=False)
    google_id   = Column(String(100), unique=True, nullable=True)
    full_name   = Column(String(120), default="")
    avatar_seed = Column(String(40),  default="")
    avatar_url  = Column(String(200), default="")  # relative path e.g. avatars/uid.jpg
    pref_model_id = Column(String(40), default=DEFAULT_MODEL_ID)
    created_at  = Column(DateTime,    default=utc_now)
    sessions    = relationship("StudySession", backref="user", lazy=True,
                                  cascade="all, delete-orphan")


class SupadataCredential(Base):
    __tablename__ = "supadata_credential"
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True)
    ciphertext = Column(LargeBinary, nullable=False)


class AuthSession(Base):
    __tablename__ = "auth_session"
    digest = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False)
    expires_at = Column(DateTime, nullable=False)


class OAuthAttempt(Base):
    __tablename__ = "oauth_attempt"
    digest = Column(String(64), primary_key=True)
    verifier = Column(String(128), nullable=False)
    expires_at = Column(DateTime, nullable=False)


class StudySession(Base):
    __tablename__ = "study_session"
    id            = Column(Integer, primary_key=True)
    sid           = Column(String(36), unique=True, default=lambda: str(uuid.uuid4()))
    user_id       = Column(Integer, ForeignKey("user.id"), nullable=False)
    topic         = Column(String(200), default="")
    category      = Column(String(80),  default="")
    knowledge_lvl = Column(String(80),  default="")
    learning_goal = Column(Text,        default="")
    time_avail    = Column(String(120), default="")
    style         = Column(String(80),  default="")
    provider      = Column(String(40),  default="groq")
    model         = Column(String(80),  default="")
    analysis      = Column(Text,        default="")
    roadmap       = Column(Text,        default="")
    resources     = Column(Text,        default="")
    summary       = Column(Text,        default="")   # auto-generated summary
    notes         = Column(Text,        default="")   # AI study notes
    youtube_url   = Column(String(500), default="")   # YouTube link if any
    youtube_id      = Column(String(20),  default="")   # extracted video ID
    transcript_json  = Column(Text,        default="")   # raw timestamped chunks JSON
    chapters_json    = Column(Text,        default="")   # YouTube chapters JSON
    video_title      = Column(String(300), default="")   # real video title from YT
    pdf_filename  = Column(String(300), default="")   # stored PDF filename
    raw_text      = Column(Text,        default="")   # pasted text content
    content_type  = Column(String(40),  default="topic")  # topic, chat, pdf, text, audio, youtube
    embed_key         = Column(String(64),  default="")   # sha256 of source bytes (stable cache key)
    annotations_json  = Column(Text, default="[]")  # PDF highlight annotations JSON
    key_concepts_json = Column(Text, default="")   # AI-extracted key concepts JSON
    source_generation = Column(Integer, nullable=False, default=0)
    figures_filename = Column(String(300), nullable=True)
    created_at    = Column(DateTime,    default=utc_now)
    interactions  = relationship("Interaction", backref="study_session", lazy=True,
                                    cascade="all, delete-orphan")


class Interaction(Base):
    __tablename__ = "interaction"
    id          = Column(Integer, primary_key=True)
    session_id  = Column(Integer, ForeignKey("study_session.id"), nullable=False)
    kind        = Column(String(40), default="chat")
    question    = Column(Text,  default="")
    answer      = Column(Text,  default="")
    thread_id   = Column(String(80), default="")
    thread_name = Column(String(200), default="New Chat")
    created_at  = Column(DateTime, default=utc_now)


class IngestionJob(Base):
    """A durable, leased source-ingestion task."""
    __tablename__ = "ingestion_job"
    id = Column(String(36), primary_key=True)
    session_id = Column(Integer, ForeignKey("study_session.id", ondelete="CASCADE"), nullable=False)
    generation = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False, default="queued")
    input_name = Column(String(200), nullable=False)
    input_title = Column(String(200), nullable=False, default="")
    input_digest = Column(String(64), nullable=False)
    input_size = Column(Integer, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    available_at = Column(DateTime, nullable=False, default=utc_now)
    lease_token = Column(String(36), nullable=True)
    lease_until = Column(DateTime, nullable=True)
    result_json = Column(Text, nullable=True)
    error_code = Column(String(40), nullable=True)
    created_at = Column(DateTime, nullable=False, default=utc_now)
    updated_at = Column(DateTime, nullable=False, default=utc_now)
