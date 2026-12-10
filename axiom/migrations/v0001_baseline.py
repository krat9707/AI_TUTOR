"""Frozen initial schema and safe adoption of the pre-versioned SQLite schema.

This revision must not import current ORM models: future model changes require a
new revision. It never deletes legacy rows or rebuilds an existing table.
"""
import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, MetaData, String, Table, Text, inspect, select
from sqlalchemy.schema import CreateColumn

metadata = MetaData()


def string(name, size, default=""):
    return Column(name, String(size), server_default=default)


def content(name, default=""):
    return Column(name, Text, server_default=default)


users = Table(
    "user", metadata,
    Column("id", Integer, primary_key=True),
    Column("uid", String(36), unique=True),
    Column("username", String(80), nullable=False, unique=True),
    Column("email", String(120), nullable=False, unique=True),
    Column("password", String(256), nullable=False),
    Column("google_id", String(100), unique=True),
    string("full_name", 120), string("avatar_seed", 40), string("avatar_url", 200),
    string("pref_model_id", 40, "groq_qwen"), string("supadata_key", 200),
    Column("created_at", DateTime),
)
sessions = Table(
    "study_session", metadata,
    Column("id", Integer, primary_key=True),
    Column("sid", String(36), unique=True),
    Column("user_id", Integer, ForeignKey("user.id"), nullable=False),
    string("topic", 200), string("category", 80), string("knowledge_lvl", 80),
    content("learning_goal"), string("time_avail", 120), string("style", 80),
    string("provider", 40, "groq"), string("model", 80),
    content("analysis"), content("roadmap"), content("resources"),
    content("summary"), content("notes"), string("youtube_url", 500),
    string("youtube_id", 20), content("transcript_json"), content("chapters_json"),
    string("video_title", 300), string("pdf_filename", 300), content("raw_text"),
    string("content_type", 40, "topic"), string("embed_key", 64),
    content("annotations_json", "[]"), content("key_concepts_json"),
    Column("created_at", DateTime),
)
interactions = Table(
    "interaction", metadata,
    Column("id", Integer, primary_key=True),
    Column("session_id", Integer, ForeignKey("study_session.id"), nullable=False),
    string("kind", 40, "chat"), content("question"), content("answer"),
    string("thread_id", 36), string("thread_name", 200, "New Chat"),
    Column("created_at", DateTime),
)
_REQUIRED = {"user": {"id", "username", "email", "password"},
             "study_session": {"id", "sid", "user_id"},
             "interaction": {"id", "session_id"}}


def _ensure_unique(connection, table, names):
    inspector = inspect(connection)
    unique = [set(c["column_names"]) for c in inspector.get_unique_constraints(table.name)]
    unique.extend(set(i["column_names"]) for i in inspector.get_indexes(table.name) if i["unique"])
    if set(names) not in unique:
        actual = Table(table.name, MetaData(), autoload_with=connection)
        Index(f"uq_{table.name}_{'_'.join(names)}", *(actual.c[n] for n in names), unique=True).create(connection)


def _verify_foreign_key(connection, child, column, parent):
    inspector = inspect(connection)
    keys = inspector.get_foreign_keys(child.name)
    if not any(fk["constrained_columns"] == [column] and fk["referred_table"] == parent.name
               and fk["referred_columns"] == ["id"] for fk in keys):
        raise RuntimeError(f"Legacy table {child.name} lacks its required foreign key; repair a copy before adoption")
    # SQLite deployments previously allowed foreign-key enforcement to be disabled.
    # Validate existing records even when the declared constraint is correct.
    missing = connection.execute(select(child.c.id).outerjoin(parent, child.c[column] == parent.c.id)
                                 .where(parent.c.id.is_(None)).limit(1)).first()
    if missing:
        raise RuntimeError(f"Orphan rows in {child.name}; repair a copy before adoption")


def upgrade(connection):
    inspector = inspect(connection)
    existing = set(inspector.get_table_names())
    # PostgreSQL must start with a fresh schema or an already-versioned database.
    # Adoption of unversioned schemas is only supported for the original SQLite layout.
    if connection.dialect.name != "sqlite" and any(t.name in existing for t in metadata.sorted_tables):
        raise RuntimeError("Unversioned PostgreSQL schema; use a fresh target or reviewed migration")
    for table in metadata.sorted_tables:
        if table.name not in existing:
            table.create(connection)
            continue
        columns = {col["name"]: col for col in inspect(connection).get_columns(table.name)}
        if not _REQUIRED[table.name].issubset(columns):
            raise RuntimeError(f"Unrecognized legacy schema for {table.name}; no changes applied")
        if inspect(connection).get_pk_constraint(table.name)["constrained_columns"] != ["id"]:
            raise RuntimeError(f"Unexpected primary key on {table.name}; no changes applied")
        for field in _REQUIRED[table.name] - {"id", "sid"}:
            if columns[field]["nullable"]:
                raise RuntimeError(f"Legacy {table.name}.{field} lacks its required NOT NULL constraint")
        for column in table.columns:
            if column.name in columns:
                continue
            # No PK/FK or other required column is silently fabricated.
            # Unique constraints for newly-added nullable identity columns are installed separately.
            additive = Column(column.name, column.type, server_default=column.server_default.arg if column.server_default is not None else None)
            ddl = str(CreateColumn(additive).compile(dialect=connection.dialect))
            quote = connection.dialect.identifier_preparer.quote
            connection.exec_driver_sql(f"ALTER TABLE {quote(table.name)} ADD COLUMN {ddl}")
    _verify_foreign_key(connection, sessions, "user_id", users)
    _verify_foreign_key(connection, interactions, "session_id", sessions)
    # Missing generated uid in older versions can be initialized without changing row IDs or passwords.
    for row in connection.execute(select(users.c.id).where(users.c.uid.is_(None))):
        connection.execute(users.update().where(users.c.id == row.id).values(uid=str(uuid.uuid4())))
    for table, columns in ((users, ["uid"]), (users, ["username"]), (users, ["email"]),
                           (users, ["google_id"]), (sessions, ["sid"])):
        _ensure_unique(connection, table, columns)
    missing_sid = connection.execute(select(sessions.c.id).where(sessions.c.sid.is_(None)).limit(1)).first()
    if missing_sid:
        raise RuntimeError("Legacy sessions have missing identifiers; repair a copy before adoption")
