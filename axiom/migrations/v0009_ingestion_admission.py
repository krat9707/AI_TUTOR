"""Enforce one active ingestion per space and index pending work."""

from sqlalchemy import Column, Index, Integer, MetaData, String, Table, text


def upgrade(connection):
    jobs = Table("ingestion_job", MetaData(), Column("session_id", Integer), Column("status", String(20)))
    active = text("status IN ('queued', 'running')")
    Index("ux_ingestion_job_active_session", jobs.c.session_id, unique=True,
          postgresql_where=active, sqlite_where=active).create(connection)
