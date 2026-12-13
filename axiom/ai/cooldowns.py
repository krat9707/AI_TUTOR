"""Share observed provider cooldowns with web and ingestion processes."""

import hashlib
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from math import ceil

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..database import Database
from ..expiring_state import clock_ms, entries, insert_entry

log = logging.getLogger(__name__)
_database: ContextVar[Database | None] = ContextVar("provider_cooldown_database", default=None)


@contextmanager
def use_provider_cooldowns(database: Database) -> Iterator[None]:
    token = _database.set(database)
    try:
        yield
    finally:
        _database.reset(token)


def provider_key(*scope: str) -> str:
    encoded = json.dumps(["axiom-provider-v1", *scope], separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def retry_after(database: Database, key: str) -> int:
    """Return known wait in seconds; callers of this diagnostic see database errors."""
    with database.session() as db:
        now = clock_ms(db.get_bind().dialect.name)
        remaining_ms = db.scalar(select(entries.c.next_at_ms - now).where(entries.c.key == key))
    return max(0, ceil((remaining_ms or 0) / 1000))


def shared_retry_after(key: str) -> int:
    if (database := _database.get()) is not None:
        try:
            return retry_after(database, key)
        except SQLAlchemyError:
            log.debug("Provider cooldown lookup unavailable")
    return 0


def record(key: str, *, wait_ms: int = 0, until_ms: int | None = None):
    if (database := _database.get()) is None:
        return
    try:
        with database.transaction() as db:
            dialect = db.get_bind().dialect.name
            deadline = until_ms if until_ms is not None else clock_ms(dialect) + wait_ms
            query = insert_entry(dialect, key, deadline)
            # An older or shorter observation cannot shorten a published cooldown.
            db.execute(query.on_conflict_do_update(index_elements=[entries.c.key],
                                                  set_={"next_at_ms": query.excluded.next_at_ms},
                                                  where=query.excluded.next_at_ms > entries.c.next_at_ms))
    except SQLAlchemyError:
        log.warning("Could not share provider cooldown; using the process-local cooldown")
