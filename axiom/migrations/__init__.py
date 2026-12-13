"""Versioned, transactional schema upgrades. Never run these from production web startup."""

from pathlib import Path

from sqlalchemy import CheckConstraint, Column, Integer, MetaData, Table, inspect, select, text
from sqlalchemy.engine import Engine

from . import (v0001_baseline, v0002_lookup_indexes, v0003_ingestion_jobs, v0004_thread_ids,
               v0005_ingestion_title, v0006_request_budgets, v0007_auth_sessions, v0008_provider_credentials,
               v0009_ingestion_admission)

_REVISIONS = (v0001_baseline, v0002_lookup_indexes, v0003_ingestion_jobs, v0004_thread_ids,
              v0005_ingestion_title, v0006_request_budgets, v0007_auth_sessions, v0008_provider_credentials,
              v0009_ingestion_admission)
LATEST_VERSION = len(_REVISIONS)
_metadata = MetaData()
_version = Table("axiom_schema_version", _metadata,
                 Column("id", Integer, primary_key=True),
                 Column("version", Integer, nullable=False),
                 CheckConstraint("id = 1"))


def _read_version(connection):
    if not inspect(connection).has_table(_version.name):
        return 0
    rows = connection.execute(select(_version.c.id, _version.c.version)).all()
    if len(rows) != 1 or rows[0].id != 1 or rows[0].version < 0:
        raise RuntimeError("Invalid database schema version record")
    return rows[0].version


def schema_version(engine: Engine):
    if engine.dialect.name == "sqlite" and engine.url.database not in (None, "", ":memory:"):
        if not Path(engine.url.database).is_file():
            return 0
    with engine.connect() as connection:
        return _read_version(connection)


def assert_current(engine: Engine):
    version = schema_version(engine)
    if version != LATEST_VERSION:
        raise RuntimeError(f"Database schema version {version}, expected {LATEST_VERSION}. Run the explicit migration command before starting Axiom.")


def upgrade_database(engine: Engine):
    """Apply immutable revisions once, under a transaction and a DB-level lock."""
    with engine.begin() as connection:
        if connection.dialect.name == "sqlite":
            # sqlite3 legacy transaction mode does not always start a transaction for DDL.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        elif connection.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(128934115, 9341)"))
        else:
            raise RuntimeError("Unsupported database dialect")
        version = _read_version(connection)
        if version > LATEST_VERSION:
            raise RuntimeError("Database is newer than this application; refusing to downgrade")
        if version == 0 and not inspect(connection).has_table(_version.name):
            _version.create(connection)
            connection.execute(_version.insert().values(id=1, version=0))
        for index in range(version, LATEST_VERSION):
            _REVISIONS[index].upgrade(connection)
            connection.execute(_version.update().where(_version.c.id == 1).values(version=index + 1))
    return LATEST_VERSION
