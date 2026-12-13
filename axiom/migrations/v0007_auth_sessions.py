"""Add revocable browser sessions and one-time OAuth attempts."""

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table


def upgrade(connection):
    metadata = MetaData()
    Table("user", metadata, Column("id", Integer, primary_key=True))
    sessions = Table("auth_session", metadata, Column("digest", String(64), primary_key=True),
                     Column("user_id", Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
                     Column("expires_at", DateTime, nullable=False))
    attempts = Table("oauth_attempt", metadata, Column("digest", String(64), primary_key=True),
                     Column("verifier", String(128), nullable=False), Column("expires_at", DateTime, nullable=False))
    Index("ix_auth_session_user", sessions.c.user_id)
    Index("ix_auth_session_expiry", sessions.c.expires_at)
    Index("ix_oauth_attempt_expiry", attempts.c.expires_at)
    sessions.create(connection)
    attempts.create(connection)
