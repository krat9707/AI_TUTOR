"""Versioned persistence and SQLAlchemy unit-of-work regressions."""
import os
import sqlite3
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import inspect, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateTable

from axiom import create_app
from axiom.database import Database, database_url
from axiom.migrations import LATEST_VERSION, assert_current, schema_version, upgrade_database
from axiom.migrations.v0001_baseline import metadata as baseline
from axiom.models import Interaction, StudySession, User
from axiom.migrations.transfer import copy_sqlite
from axiom.web_db import db


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "fixture.db"
        self.database = Database(database_url(None, self.path))
        self.addCleanup(self.database.close)

    def test_explicit_upgrade_and_idempotence(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(schema_version(self.database.engine), 0)
        self.assertFalse(self.path.exists())
        with self.assertRaisesRegex(RuntimeError, "explicit migration"):
            assert_current(self.database.engine)
        self.assertEqual(upgrade_database(self.database.engine), LATEST_VERSION)
        with self.database.transaction() as session:
            session.add(User(username="fixture", email="fixture@example.test", password="fixture-hash"))
        self.assertEqual(upgrade_database(self.database.engine), LATEST_VERSION)
        assert_current(self.database.engine)
        with self.database.session() as session:
            user = session.scalars(select(User)).one()
            self.assertEqual(user.password, "fixture-hash")
            self.assertEqual(user.username, "fixture")
        indexes = inspect(self.database.engine).get_indexes("study_session")
        self.assertIn("ix_study_session_user_created", {index["name"] for index in indexes})

    def test_failed_adoption_rolls_back_ddl_and_preserves_rows(self):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute('CREATE TABLE "user" (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, email TEXT NOT NULL UNIQUE, password TEXT NOT NULL)')
            connection.execute('CREATE TABLE study_session (id INTEGER PRIMARY KEY, sid TEXT UNIQUE, user_id INTEGER NOT NULL REFERENCES "user"(id))')
            connection.execute("INSERT INTO study_session VALUES (7, 'orphan-fixture', 999)")
        with self.assertRaisesRegex(RuntimeError, "Orphan rows"):
            upgrade_database(self.database.engine)
        self.assertEqual(schema_version(self.database.engine), 0)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM study_session").fetchall(), [(7, "orphan-fixture", 999)])
            self.assertEqual({r[1] for r in connection.execute('PRAGMA table_info("user")')}, {"id", "username", "email", "password"})
            self.assertNotIn("axiom_schema_version", {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")})

    def test_foreign_keys_and_rollback(self):
        upgrade_database(self.database.engine)
        with self.assertRaises(IntegrityError):
            with self.database.transaction() as session:
                session.add(StudySession(user_id=12345, topic="orphan"))
        with self.database.session() as session:
            self.assertEqual(session.scalars(select(StudySession)).all(), [])
            session.add(User(username="uncommitted", email="fixture@example.test", password="fixture-hash"))
            session.flush()
        with self.database.session() as session:
            self.assertEqual(session.scalars(select(User)).all(), [])

    def test_concurrent_upgrades_serialize(self):
        other = Database(database_url(None, self.path))
        self.addCleanup(other.close)
        barrier = threading.Barrier(2)
        def run(database):
            barrier.wait(timeout=5)
            return upgrade_database(database.engine)
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(run, self.database)
            b = pool.submit(run, other)
            self.assertEqual(a.result(timeout=20), LATEST_VERSION)
            self.assertEqual(b.result(timeout=20), LATEST_VERSION)
        assert_current(self.database.engine)

    def test_web_startup_does_not_migrate_non_test_database(self):
        with patch.dict(os.environ, {"AXIOM_ENV": "development", "DATABASE_URL": ""}):
            config = {"AXIOM_ENV": "development", "TESTING": False, "SECRET_KEY": "fixture", "SQLALCHEMY_DATABASE_URI": str(self.database.engine.url), "UPLOAD_FOLDER": str(self.root / "uploads")}
            with self.assertRaisesRegex(RuntimeError, "explicit migration"):
                create_app(config)
            self.assertFalse(self.path.exists())
            upgrade_database(self.database.engine)
            app = create_app(config)
            self.assertEqual(app.test_client().get("/health/live").status_code, 200)
            self.assertEqual(app.test_client().get("/health/ready").json["status"], "ready")
            self.addCleanup(app.extensions["axiom_database"].close)
            with app.app_context():
                db.session.add(User(username="not-committed", email="fixture@example.test", password="fixture-hash"))
                db.session.flush()
            with app.app_context():
                self.assertEqual(db.session.scalars(select(User)).all(), [])

    def test_copy_sqlite_preserves_accounts_relationships_and_content(self):
        upgrade_database(self.database.engine)
        with self.database.transaction() as session:
            user = User(id=17, username="fixture", email="fixture@example.test", password="fixture-hash", google_id="oidc-subject")
            session.add(user)
            session.flush()
            study = StudySession(id=29, user_id=user.id, topic="Fixture", notes="Original notes", raw_text="Original source")
            session.add(study)
            session.flush()
            session.add(Interaction(id=41, session_id=study.id, question="Original question", answer="Original answer", thread_id="pdf_chat_" + "f" * 36))
        target = Database(database_url(None, self.root / "copy.db"))
        self.addCleanup(target.close)
        upgrade_database(target.engine)
        self.assertEqual(copy_sqlite(self.path, target), {"user": 1, "study_session": 1, "interaction": 1, "ingestion_job": 0})
        with target.session() as session:
            copied = session.get(User, 17)
            self.assertEqual((copied.password, copied.google_id), ("fixture-hash", "oidc-subject"))
            study = session.get(StudySession, 29)
            self.assertEqual((study.user_id, study.notes, study.raw_text), (17, "Original notes", "Original source"))
            interaction = session.get(Interaction, 41)
            self.assertEqual((interaction.session_id, interaction.question, interaction.answer), (29, "Original question", "Original answer"))
            self.assertEqual(interaction.thread_id, "pdf_chat_" + "f" * 36)
        with self.assertRaisesRegex(RuntimeError, "Target contains"):
            copy_sqlite(self.path, target)
        with self.database.session() as session:
            self.assertEqual(session.get(User, 17).password, "fixture-hash")

    def test_transfer_rejects_oversize_values_without_partial_import(self):
        upgrade_database(self.database.engine)
        with self.database.transaction() as session:
            user = User(username="fixture", email="fixture@example.test", password="fixture-hash")
            session.add(user)
            session.flush()
            session.add(StudySession(user_id=user.id, topic="X" * 201))
        target = Database(database_url(None, self.root / "copy.db"))
        self.addCleanup(target.close)
        upgrade_database(target.engine)
        with self.assertRaisesRegex(ValueError, "study_session.topic"):
            copy_sqlite(self.path, target)
        with target.session() as session:
            self.assertEqual(session.scalars(select(User)).all(), [])
            self.assertEqual(session.scalars(select(StudySession)).all(), [])

    def test_postgresql_url_and_schema_ddl_compile(self):
        url = database_url("postgres://example.test/fixture?sslmode=verify-full", self.path)
        self.assertEqual(url.drivername, "postgresql+psycopg")
        self.assertEqual(url.query["sslmode"], "verify-full")
        ddl = "\n".join(str(CreateTable(table).compile(dialect=postgresql.dialect())) for table in baseline.sorted_tables)
        self.assertIn("SERIAL", ddl)
        self.assertIn("FOREIGN KEY(session_id)", ddl)
        self.assertIn("FOREIGN KEY(user_id)", ddl)
