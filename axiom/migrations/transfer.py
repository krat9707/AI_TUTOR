"""Verified data copy from a consistent legacy SQLite backup into an empty target.

No source rows are changed. The target must be migrated separately and offline
for cutover. Media/cache files are not part of this relational data transfer.
"""
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import String, select, text
from ..models import StudySession, Interaction, IngestionJob

from ..database import Database, database_url
from . import assert_current, upgrade_database
from .v0001_baseline import users

_TABLES = (users, StudySession.__table__, Interaction.__table__, IngestionJob.__table__)
_BATCH_SIZE = 500


def _snapshot(path: Path, destination: Path):
    if not path.is_file():
        raise ValueError("SQLite source must be an existing file")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(destination)) as target:
            source.backup(target)
    destination.chmod(0o600)


def _serialize(value):
    if isinstance(value, datetime):
        return value.isoformat(timespec="microseconds")
    raise TypeError("Unsupported database value")


def _rows(connection, table):
    query = select(table).order_by(table.c.id).execution_options(yield_per=_BATCH_SIZE)
    return connection.execute(query).mappings()


def _digest_row(digest, row):
    # Length prefix avoids ambiguous concatenation. Only the digest is retained.
    encoded = json.dumps(dict(row), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=_serialize).encode("utf-8")
    digest.update(len(encoded).to_bytes(8, "big"))
    digest.update(encoded)


def _validate_lengths(table, row):
    for column in table.columns:
        if isinstance(column.type, String) and column.type.length is not None:
            value = row[column.name]
            if value is not None and (not isinstance(value, str) or len(value) > column.type.length):
                # Do not print the sensitive value or truncate it to fit PostgreSQL.
                raise ValueError(f"Source field {table.name}.{column.name} exceeds target type constraints")


def _reset_postgres_sequences(connection):
    for table in _TABLES[:3]:
        name = connection.dialect.identifier_preparer.quote(table.name)
        # The table names are constants. pg_get_serial_sequence looks up the actual sequence.
        result = connection.execute(text("SELECT pg_get_serial_sequence(:table, 'id')"), {"table": name}).scalar_one()
        if not result:
            raise RuntimeError("Target primary key sequence missing")
        maximum = connection.execute(select(table.c.id).order_by(table.c.id.desc()).limit(1)).scalar_one_or_none()
        connection.execute(text("SELECT setval(CAST(:seq AS regclass), :value, :used)"),
                           {"seq": result, "value": maximum if maximum is not None else 1, "used": maximum is not None})


def copy_sqlite(source_path: Path, target: Database) -> dict[str, int]:
    """Copy a private snapshot, preserve keys, verify row digests, commit all or none."""
    assert_current(target.engine)
    if target.engine.dialect.name == "sqlite" and target.engine.url.database not in (None, "", ":memory:"):
        if source_path.resolve() == Path(target.engine.url.database).resolve():
            raise ValueError("Source and target databases must be different")
    with TemporaryDirectory(prefix="axiom-migrate-") as directory:
        snapshot = Path(directory) / "snapshot.db"
        _snapshot(source_path, snapshot)
        source = Database(database_url(None, snapshot))
        try:
            upgrade_database(source.engine)
            counts = {}
            with source.engine.connect() as origin, target.engine.begin() as destination:
                if destination.dialect.name == "sqlite":
                    destination.exec_driver_sql("BEGIN IMMEDIATE")
                elif destination.dialect.name == "postgresql":
                    destination.execute(text('LOCK TABLE "user", study_session, interaction, ingestion_job IN ACCESS EXCLUSIVE MODE'))
                if origin.execute(select(IngestionJob.id).where(IngestionJob.status.in_(("queued", "running"))).limit(1)).first():
                    raise RuntimeError("Drain active ingestion jobs before copying; staged inputs require their own media migration")
                for table in _TABLES:
                    if destination.execute(select(table.c.id).limit(1)).first():
                        raise RuntimeError("Target contains existing records; refusing to overwrite or merge")
                for table in _TABLES:
                    expected = hashlib.sha256()
                    count = 0
                    with _rows(origin, table) as rows:
                        for batch in rows.partitions(_BATCH_SIZE):
                            values = []
                            for row in batch:
                                _validate_lengths(table, row)
                                _digest_row(expected, row)
                                values.append(dict(row))
                            destination.execute(table.insert(), values)
                            count += len(values)
                    actual = hashlib.sha256()
                    actual_count = 0
                    with _rows(destination, table) as rows:
                        for row in rows:
                            _digest_row(actual, row)
                            actual_count += 1
                    if count != actual_count or expected.digest() != actual.digest():
                        raise RuntimeError(f"Verification failed for {table.name}; transfer rolled back")
                    counts[table.name] = count
                if destination.dialect.name == "postgresql":
                    _reset_postgres_sequences(destination)
            return counts
        finally:
            source.close()
