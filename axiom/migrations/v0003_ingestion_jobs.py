"""Durable document-work queue and source replacement fencing."""
from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table, Text


def upgrade(connection):
    connection.exec_driver_sql("ALTER TABLE study_session ADD COLUMN source_generation INTEGER NOT NULL DEFAULT 0")
    connection.exec_driver_sql("ALTER TABLE study_session ADD COLUMN figures_filename VARCHAR(300)")
    metadata = MetaData()
    Table("study_session", metadata, autoload_with=connection)
    job = Table(
        "ingestion_job", metadata,
        Column("id", String(36), primary_key=True),
        Column("session_id", Integer, ForeignKey("study_session.id", ondelete="CASCADE"), nullable=False),
        Column("generation", Integer, nullable=False),
        Column("status", String(20), nullable=False),
        Column("input_name", String(200), nullable=False),
        Column("input_digest", String(64), nullable=False),
        Column("input_size", Integer, nullable=False),
        Column("attempts", Integer, nullable=False),
        Column("available_at", DateTime, nullable=False),
        Column("lease_token", String(36)), Column("lease_until", DateTime),
        Column("result_json", Text), Column("error_code", String(40)),
        Column("created_at", DateTime, nullable=False), Column("updated_at", DateTime, nullable=False),
        CheckConstraint("status IN ('queued','running','succeeded','failed','cancelled')"),
        CheckConstraint("generation > 0 AND attempts >= 0 AND input_size > 0"),
    )
    job.create(connection)
    Index("ix_ingestion_job_available", job.c.status, job.c.available_at, job.c.created_at).create(connection)
    Index("ix_ingestion_job_lease", job.c.status, job.c.lease_until).create(connection)
    Index("ix_ingestion_job_session", job.c.session_id, job.c.generation).create(connection)
