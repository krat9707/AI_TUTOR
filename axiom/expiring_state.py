"""Short-lived counters and deadlines stored in the existing request budget table."""

from sqlalchemy import BigInteger, Column, MetaData, String, Table, cast, extract, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

entries = Table("request_budget", MetaData(), Column("key", String(64), primary_key=True),
                Column("next_at_ms", BigInteger, nullable=False))


def clock_ms(dialect):
    if dialect == "postgresql":
        epoch_ms = func.floor(extract("epoch", func.statement_timestamp()) * 1000)
    else:
        epoch_ms = func.round((func.julianday("now") - 2440587.5) * 86400000)
    return cast(epoch_ms, BigInteger)


def insert_entry(dialect, key, deadline):
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    return insert(entries).values(key=key, next_at_ms=deadline)
