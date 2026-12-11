"""Check Axiom's migration and document queue on a disposable PostgreSQL cluster.

Install with `poetry install -E postgres` and put `initdb` and `pg_ctl` on PATH.
Run `poetry run python scripts/test_postgres.py` from the project directory.
"""

import os
import secrets
import socket
import subprocess
import sys
import unittest
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import URL, select
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom import create_app
from axiom.database import Database, database_url
from axiom.migrations import LATEST_VERSION, schema_version, upgrade_database
from axiom.migrations.transfer import copy_sqlite
from axiom.models import IngestionJob, Interaction, StudySession, User, utc_now
from axiom.services import jobs
from axiom.storage import LocalDocumentSpool
from axiom.worker import process_once


class PostgresTests(unittest.TestCase):
    def __init__(self, method, directory):
        super().__init__(method)
        self.directory = directory
        self.url = URL.create("postgresql+psycopg", username="axiom_fixture", database="postgres",
                              query={"host": str(directory), "port": "5432"})

    def test_transfer_and_reopen(self):
        source_path = self.directory / "source.db"
        source = Database(database_url(None, source_path))
        self.addCleanup(source.close)
        upgrade_database(source.engine)
        thread_id = "pdf_chat_" + "a" * 36
        password = "fixture-password"
        with source.transaction() as session:
            owner = User(id=31, username="fixture", email="fixture@example.test",
                         password=generate_password_hash(password))
            study = StudySession(id=47, user=owner, topic="Algebra", content_type="pdf",
                                 notes="Réviser les équations", summary="**Saved summary**")
            interaction = Interaction(id=59, study_session=study, thread_id=thread_id,
                                      question="What is a coefficient?", answer="A **multiplier**.")
            session.add(interaction)
            session.flush()
            session.add(IngestionJob(id="fixture-job", session_id=study.id, generation=1,
                                     status="succeeded", input_name="fixture.txt",
                                     input_digest="b" * 64, input_size=10))
        sid = study.sid

        target = Database(self.url)
        self.addCleanup(target.close)
        self.assertEqual(schema_version(target.engine), 0)
        self.assertEqual(upgrade_database(target.engine), LATEST_VERSION)

        # The account batch is inserted before validation reaches the study session.
        with source.transaction() as session:
            session.get(StudySession, study.id).topic = "X" * 201
        with self.assertRaisesRegex(ValueError, "study_session.topic"):
            copy_sqlite(source_path, target)
        with target.session() as session:
            for model in (User, StudySession, Interaction, IngestionJob):
                self.assertIsNone(session.scalar(select(model.id).limit(1)))
        with source.transaction() as session:
            session.get(StudySession, study.id).topic = "Algebra"

        self.assertEqual(copy_sqlite(source_path, target),
                         {"user": 1, "study_session": 1, "interaction": 1, "ingestion_job": 1})
        self.assertEqual(upgrade_database(target.engine), LATEST_VERSION)
        with self.assertRaisesRegex(RuntimeError, "Target contains"):
            copy_sqlite(source_path, target)

        app = create_app({"AXIOM_ENV": "development", "SECRET_KEY": "fixture-only",
                          "DATABASE_URL": str(self.url), "UPLOAD_FOLDER": str(self.directory / "uploads")})
        self.addCleanup(app.extensions["axiom_database"].close)
        client = app.test_client()
        self.assertEqual(client.get("/health/ready").json["status"], "ready")

        def post(path, **data):
            with client.session_transaction() as session:
                token = session.setdefault("csrf_token", secrets.token_urlsafe(32))
            response = client.post(path, json=data, headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 200, response.json)
            return response.json

        post("/api/auth/login", identifier="fixture", password=password)
        session_path = f"/api/session/{sid}"
        reopened = client.get(f"{session_path}/data").json
        self.assertEqual(reopened["notes"], "Réviser les équations")
        self.assertEqual(reopened["summary"], "**Saved summary**")
        messages = client.get(f"{session_path}/thread/{thread_id}/messages").json["messages"]
        self.assertEqual(messages[0]["content"], "What is a coefficient?")
        self.assertEqual(messages[1]["content"], "A **multiplier**.")
        self.assertIn("<strong>multiplier</strong>", messages[1]["content_html"])

        post("/api/auth/register", username="second", email="second@example.test", password=password)
        self.assertEqual(client.get(f"{session_path}/data").status_code, 404)
        new_sid = post("/api/session/create", topic="Geometry")["sid"]
        with target.transaction() as session:
            new_study = session.scalars(select(StudySession).where(StudySession.sid == new_sid)).one()
            self.assertEqual(new_study.id, 48)
            self.assertEqual(new_study.user_id, 32)
            new_message = Interaction(study_session=new_study, question="Fixture")
            session.add(new_message)
            session.flush()
            self.assertEqual(new_message.id, 60)
            self.assertEqual(session.get(IngestionJob, "fixture-job").status, "succeeded")

    def test_locked_expired_job_does_not_stall_another_upload(self):
        admin = Database(self.url)
        self.addCleanup(admin.close)
        with admin.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE queue_fixture")
        url = self.url.set(database="queue_fixture").update_query_dict({"options": "-c lock_timeout=500ms"})
        database = Database(url)
        self.addCleanup(database.close)
        upgrade_database(database.engine)

        uploads = str(self.directory / "queue-uploads")
        spool = LocalDocumentSpool(uploads)
        expired_id, ready_id = str(uuid4()), str(uuid4())
        lesson = "Synthetic geometry lesson"
        digest, size = spool.stage(ready_id, BytesIO(lesson.encode()), "txt")
        with database.transaction() as session:
            owner = User(username="fixture", email="fixture@example.test", password="fixture-hash")
            earlier = StudySession(user=owner, topic="Earlier upload", raw_text="Keep this source")
            later = StudySession(user=owner, topic="Ready upload")
            session.add_all([earlier, later])
            session.flush()
            expired = jobs.enqueue(session, earlier, expired_id, "earlier.txt", digest, size)
            expired.status = "running"
            expired.attempts = jobs.MAX_ATTEMPTS
            expired.lease_token = str(uuid4())
            expired.lease_until = utc_now() - timedelta(seconds=1)
            jobs.enqueue(session, later, ready_id, "lesson.txt", digest, size)

        with database.transaction() as lock_holder:
            lock_holder.get(IngestionJob, expired_id, with_for_update=True)
            with patch("axiom.ai.retrieval.embedding_models", return_value={}):
                self.assertTrue(process_once(database, uploads))
            self.assertFalse(spool.path(ready_id).exists())
            with database.session() as session:
                ready = session.get(IngestionJob, ready_id)
                self.assertEqual((ready.status, ready.attempts), ("succeeded", 1))
                self.assertEqual(session.get(StudySession, later.id).raw_text, lesson)
                self.assertEqual(session.get(IngestionJob, expired_id).status, "running")

        self.assertFalse(process_once(database, uploads))
        with database.session() as session:
            expired = session.get(IngestionJob, expired_id)
            self.assertEqual((expired.status, expired.error_code), ("failed", "attempts_exhausted"))
            self.assertIsNone(expired.lease_token)
            self.assertIsNone(expired.lease_until)
            self.assertEqual(session.get(StudySession, earlier.id).raw_text, "Keep this source")


def main():
    # libpq must not inherit a production host, service or connection option.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("PG")}
    environment["PYTHON_DOTENV_DISABLED"] = "1"
    with patch.dict(os.environ, environment, clear=True), TemporaryDirectory(prefix="axiom-pg-", dir="/tmp") as tmp:
        directory = Path(tmp)
        data = directory / "data"
        subprocess.run(["initdb", "-D", data, "-U", "axiom_fixture", "--auth=trust",
                        "--encoding=UTF8", "--no-locale", "--no-sync"],
                       check=True, stdout=subprocess.DEVNULL)
        with (data / "postgresql.conf").open("a") as config:
            config.write(f"\nlisten_addresses = ''\nunix_socket_directories = '{directory}'\nport = 5432\n")
        control = ["pg_ctl", "-D", data, "-w"]
        subprocess.run([*control, "-l", directory / "postgres.log", "start"], check=True)
        try:
            with (
                patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network connection")),
                patch.object(socket.socket, "connect_ex", side_effect=AssertionError("Unexpected network connection")),
            ):
                suite = unittest.TestSuite(PostgresTests(method, directory)
                                           for method in unittest.defaultTestLoader.getTestCaseNames(PostgresTests))
                result = unittest.TextTestRunner(verbosity=2).run(suite)
            return not result.wasSuccessful()
        finally:
            subprocess.run([*control, "-m", "fast", "stop"], check=True)


if __name__ == "__main__":
    raise SystemExit(main())
