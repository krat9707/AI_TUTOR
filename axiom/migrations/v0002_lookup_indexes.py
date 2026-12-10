"""Lookup indexes for history, authorization and chronological conversations."""

from sqlalchemy import Index, MetaData, Table


def upgrade(connection):
    metadata = MetaData()
    sessions = Table("study_session", metadata, autoload_with=connection)
    interactions = Table("interaction", metadata, autoload_with=connection)
    for index in (
        Index("ix_study_session_user_created", sessions.c.user_id, sessions.c.created_at),
        Index("ix_interaction_session_thread_created", interactions.c.session_id, interactions.c.thread_id, interactions.c.created_at),
        Index("ix_interaction_session_kind_created", interactions.c.session_id, interactions.c.kind, interactions.c.created_at),
    ):
        index.create(connection, checkfirst=True)
