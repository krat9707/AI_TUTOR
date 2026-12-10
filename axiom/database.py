"""Framework-independent SQLAlchemy database engine and unit of work."""

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import URL, create_engine, event, make_url
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


class Base(DeclarativeBase):
    pass


def database_url(value: str | None, default_path: Path) -> URL:
    if not value:
        return URL.create("sqlite", database=str(default_path.resolve()))
    url = make_url(value)
    if url.drivername in {"postgres", "postgresql"}:
        url = url.set(drivername="postgresql+psycopg")
    if url.drivername not in {"sqlite", "sqlite+pysqlite", "postgresql+psycopg"}:
        raise ValueError("Database must be SQLite or PostgreSQL using psycopg")
    return url


class Database:
    """One engine/pool per application process; a separate Session per unit of work."""

    def __init__(self, url: URL, *, pool_size: int = 5, max_overflow: int = 2,
                 pool_timeout: int = 15):
        if not (1 <= pool_size <= 100 and 0 <= max_overflow <= 100 and 1 <= pool_timeout <= 120):
            raise ValueError("Invalid database pool configuration")
        options = {"pool_pre_ping": True, "hide_parameters": True}
        if url.get_backend_name() == "sqlite":
            options["connect_args"] = {"timeout": 10}
            if url.database not in (None, "", ":memory:"):
                options.update(pool_size=pool_size, max_overflow=max_overflow, pool_timeout=pool_timeout)
        else:
            options.update(pool_size=pool_size, max_overflow=max_overflow,
                           pool_timeout=pool_timeout, pool_recycle=1800,
                           connect_args={"connect_timeout": 10})
        self.engine: Engine = create_engine(url, **options)
        if url.get_backend_name() == "sqlite":
            @event.listens_for(self.engine, "connect")
            def enforce_sqlite_constraints(connection, _):
                cursor = connection.cursor()
                try:
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.execute("PRAGMA busy_timeout=10000")
                finally:
                    cursor.close()
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Explicit commit/rollback in services; unfinished transactions roll back on close."""
        with self.session_factory() as session:
            yield session

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Worker/service unit of work with automatic commit or rollback."""
        with self.session_factory.begin() as session:
            yield session

    def close(self):
        self.engine.dispose()
