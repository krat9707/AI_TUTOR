"""Check Axiom's migration, document queue, and ASGI tutor on disposable PostgreSQL.

Install with `poetry install -E postgres` and put `initdb` and `pg_ctl` on PATH.
Run `poetry run python scripts/test_postgres.py` from the project directory.
"""

import asyncio
import os
import socket
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import literal, select
from werkzeug.security import generate_password_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from axiom import create_app
from axiom.ai import cooldowns
from axiom.ai.assistant import StudyAssistantHandler
from axiom.database import Database, database_url
from axiom.migrations import LATEST_VERSION, schema_version, upgrade_database
from axiom.migrations.transfer import copy_sqlite
from axiom.models import IngestionJob, Interaction, StudySession, User, utc_now
from axiom.rate_limits import _budgets, prune_expired
from axiom.s3_storage import S3ObjectStore
from axiom.services import history, jobs
from axiom.services.auth_sessions import issue
from axiom.storage import LocalObjectStore, SourceSpool, StorageUnavailable
from axiom.worker import process_once
from scripts.media_fixture import wav_fixture
from scripts.postgres_fixture import temporary_postgres


class PostgresTests(unittest.TestCase):
    def __init__(self, method, directory, url):
        super().__init__(method)
        self.directory = directory
        self.url = url

    @unittest.skipUnless(find_spec("boto3"), "Install the S3 extra")
    def test_bucket_writers_share_a_postgres_lock_and_preserve_the_first_bytes(self):
        from botocore.exceptions import ClientError

        source = self.directory / "bucket-lock-source"
        source.write_bytes(b"original")
        replacement = self.directory / "bucket-lock-replacement"
        replacement.write_bytes(b"replacement")
        writing, release = Event(), Event()
        contents = {}

        def head_object(*, Bucket, Key):
            if Key not in contents:
                raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
            return {"ContentLength": len(contents[Key]), "LastModified": utc_now()}

        def put_object(*, Bucket, Key, Body, ContentLength):
            writing.set()
            if not release.wait(5):
                raise AssertionError("Test did not release the writer")
            contents[Key] = Body.read()
            self.assertEqual(len(contents[Key]), ContentLength)

        client = Mock()
        client.head_object.side_effect = head_object
        client.put_object.side_effect = put_object
        stores = []
        for _ in range(2):
            database = Database(self.url)
            self.addCleanup(database.close)
            stores.append(S3ObjectStore("fixture", prefix="media", client=client, write_engine=database.engine))
        first, second = stores
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(first.put_file, "document", source)
            try:
                self.assertTrue(writing.wait(5))
                with self.assertRaises(StorageUnavailable):
                    second.put_file("document", replacement)
            finally:
                release.set()
            pending.result()
        with self.assertRaises(FileExistsError):
            second.put_file("document", replacement)
        self.assertEqual(contents, {"media/document": b"original"})
        self.assertEqual(client.put_object.call_count, 1)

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
        with target.session() as session:
            cards = history.page_data(session, session.get(User, 31))["spaces"]
            self.assertEqual(len(cards), 1)
            self.assertEqual((cards[0]["title"], cards[0]["type"], cards[0]["messageCount"]),
                             ("Algebra", "pdf", 1))
            self.assertNotIn("notes", cards[0])
        self.assertEqual(upgrade_database(target.engine), LATEST_VERSION)
        with self.assertRaisesRegex(RuntimeError, "Target contains"):
            copy_sqlite(source_path, target)

        app = create_app({"AXIOM_ENV": "development", "SECRET_KEY": "fixture-only",
                          "DATABASE_URL": str(self.url), "UPLOAD_FOLDER": str(self.directory / "uploads")})
        self.addCleanup(app.state.database.close)
        client = self.enterContext(TestClient(app, follow_redirects=False))
        self.assertEqual(client.get("/health/ready").json()["status"], "ready")

        def post(path, **data):
            cookies = app.state.cookies
            session = cookies.open(client.cookies.get(cookies.name))
            if "csrf_token" not in session:
                client.get("/history" if session.get("user_id") else "/login")
                session = cookies.open(client.cookies.get(cookies.name))
            token = session["csrf_token"]
            response = client.post(path, json=data, headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 200, response.json())
            return response.json()

        post("/api/auth/login", identifier="fixture", password=password)
        session_path = f"/api/session/{sid}"
        reopened = client.get(f"{session_path}/data").json()
        self.assertEqual(reopened["notes"], "Réviser les équations")
        self.assertEqual(reopened["summary"], "**Saved summary**")
        messages = client.get(f"{session_path}/thread/{thread_id}/messages").json()["messages"]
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
        spool = SourceSpool(LocalObjectStore(uploads))
        expired_id, ready_id = str(uuid4()), str(uuid4())
        lesson = "Synthetic geometry lesson"
        digest, size = spool.stage(ready_id, BytesIO(wav_fixture()), "wav")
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
            jobs.enqueue(session, later, ready_id, "lesson.wav", digest, size, title="Geometry recording")

        with database.transaction() as lock_holder:
            lock_holder.get(IngestionJob, expired_id, with_for_update=True)
            queue = jobs.queue_status(database)
            self.assertEqual((queue["queued_ready"], queue["running"], queue["expired_leases"]), (1, 1, 1))
            self.assertGreaterEqual(queue["oldest_ready_seconds"], 0)
            with (
                patch("axiom.ai.retrieval.embedding_models", return_value={}),
                patch("axiom.services.audio_ingestion.transcribe_audio", return_value=lesson),
            ):
                self.assertTrue(process_once(database, uploads))
            self.assertFalse(spool.storage.local_path(spool.key(ready_id)).exists())
            with database.session() as session:
                ready = session.get(IngestionJob, ready_id)
                self.assertEqual((ready.status, ready.attempts), ("succeeded", 1))
                study = session.get(StudySession, later.id)
                self.assertEqual((study.raw_text, study.content_type, study.topic),
                                 (lesson, "audio", "Geometry recording"))
                self.assertEqual(session.get(IngestionJob, expired_id).status, "running")

        self.assertFalse(process_once(database, uploads))
        self.assertEqual(jobs.queue_status(database), {"queued_ready": 0, "queued_delayed": 0, "running": 0,
                                                       "expired_leases": 0, "active_input_bytes": 0, "oldest_ready_seconds": None})
        with database.session() as session:
            expired = session.get(IngestionJob, expired_id)
            self.assertEqual((expired.status, expired.error_code), ("failed", "attempts_exhausted"))
            self.assertIsNone(expired.lease_token)
            self.assertIsNone(expired.lease_until)
            self.assertEqual(session.get(StudySession, earlier.id).raw_text, "Keep this source")

    def test_asgi_generation_releases_connections_and_rejects_replaced_sources(self):
        admin = Database(self.url)
        self.addCleanup(admin.close)
        with admin.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE tutor_fixture")
        app = create_app({
            "TESTING": True, "SECRET_KEY": "fixture-only",
            "DATABASE_URL": str(self.url.set(database="tutor_fixture")),
            "UPLOAD_FOLDER": str(self.directory / "tutor-uploads"),
            "DB_POOL_SIZE": 1, "DB_MAX_OVERFLOW": 0, "DB_POOL_TIMEOUT": 1, "AXIOM_TUTOR_CONCURRENCY": 1,
        })
        database = app.state.database
        with database.transaction() as session:
            owner = User(username="student", email="student@example.test", password="fixture-hash")
            study = StudySession(user=owner, topic="Equations")
            session.add(study)
            session.flush()
            state = {}
            issue(session, state, owner.id)
            state["csrf_token"] = "test-token"
        cookie = app.state.cookies.serializer.dumps(state)
        headers = {"Cookie": f"session={cookie}", "X-CSRF-Token": "test-token"}
        path = f"/api/session/{study.sid}"
        entered, release = Event(), Event()

        def delayed_result():
            entered.set()
            if not release.wait(5):
                raise AssertionError("Generation fixture timed out")
            return "Outdated generated text"

        async def overlap_requests():
            asgi = app
            async with asgi.router.lifespan_context(asgi), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=asgi), base_url="http://localhost", headers=headers,
            ) as client:
                with (
                    patch.object(StudyAssistantHandler, "summarize_content", side_effect=delayed_result),
                    patch.object(StudyAssistantHandler, "generate_notes", return_value="Fresh notes") as generate_notes,
                ):
                    summary = asyncio.create_task(client.post(f"{path}/summarize"))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                        # The only database connection must be available while the provider waits.
                        current = await client.get(f"{path}/data")
                        self.assertEqual(current.status_code, 200)
                        stats = await client.get("/api/user/stats")
                        self.assertEqual((stats.status_code, stats.json()["total_sessions"]), (200, 1))
                        cleared = await client.post(f"{path}/clear_docs")
                        self.assertEqual(cleared.status_code, 200)
                        # A second provider request waits for the single generation slot.
                        notes = asyncio.create_task(client.post(f"{path}/notes"))
                        done, _ = await asyncio.wait([notes], timeout=0.1)
                        self.assertFalse(done)
                        generate_notes.assert_not_called()
                    finally:
                        release.set()
                    self.assertEqual((await summary).status_code, 409)
                    self.assertEqual((await notes).json(), {"ok": True, "result": "Fresh notes"})

                    entered.clear()
                    release.clear()
                    generate_notes.side_effect = delayed_result
                    notes = asyncio.create_task(client.post(f"{path}/notes"))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                        edit = await client.post(f"{path}/save_notes", json={"notes": "Student's own notes"})
                        self.assertEqual(edit.status_code, 200)
                    finally:
                        release.set()
                    self.assertEqual((await notes).status_code, 409)
                    with database.session() as session:
                        saved = session.get(StudySession, study.id)
                        self.assertEqual((saved.summary, saved.notes, saved.source_generation),
                                         ("", "Student's own notes", 1))
                        self.assertEqual(session.scalars(select(Interaction.kind)).all(), ["notes"])

                    entered.clear()
                    release.clear()
                    app.state.tutor_capacity.wait_seconds = 0.05
                    notes = asyncio.create_task(client.post(f"{path}/notes"))
                    try:
                        self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                        waiting = await client.post(f"{path}/summarize")
                        self.assertEqual((waiting.status_code, waiting.json()["error_code"], waiting.headers["Retry-After"]),
                                         (503, "tutor_busy", "1"))
                        # Even after the provider returns, publication must handle a busy pool.
                        with database.engine.connect():
                            release.set()
                            publication = await notes
                        self.assertEqual((publication.status_code, publication.json()["error_code"],
                                          publication.headers["Retry-After"]), (503, "database_busy", "1"))
                    finally:
                        release.set()
                    self.assertEqual((await client.get(f"{path}/data")).json()["notes"], "Student's own notes")

        asyncio.run(overlap_requests())

    def test_tutor_request_budget_is_atomic_across_web_replicas(self):
        admin = Database(self.url)
        self.addCleanup(admin.close)
        with admin.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE request_budget_fixture")
        configuration = {"TESTING": True, "SECRET_KEY": "request-budget-fixture",
                         "DATABASE_URL": str(self.url.set(database="request_budget_fixture")),
                         "AVATAR_FOLDER": str(self.directory / "rate-avatars"), "AXIOM_TUTOR_CONCURRENCY": 16,
                         "AXIOM_TUTOR_REQUEST_BURST": 5}
        first, second = [create_app({**configuration, "UPLOAD_FOLDER": str(self.directory / label)})
                         for label in ("rate-first", "rate-second")]
        for app in (first, second):
            self.addCleanup(app.state.database.close)
        database = first.state.database
        with database.transaction() as session:
            owned = [StudySession(topic="Fixture lesson", user=User(username=f"fixture-{i}",
                        email=f"fixture-{i}@example.test", password="fixture-only")) for i in range(2)]
            session.add_all(owned)
            session.flush()
            credentials = []
            for study in owned:
                state = {}
                issue(session, state, study.user_id)
                state["csrf_token"] = "test-token"
                token = first.state.cookies.serializer.dumps(state)
                credentials.append((f"/api/session/{study.sid}", {"Cookie": f"session={token}", "X-CSRF-Token": "test-token"}))

        async def race():
            async with (
                httpx.AsyncClient(transport=httpx.ASGITransport(app=first), base_url="http://localhost") as a,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=second), base_url="http://localhost") as b,
            ):
                async def ask(client, question, learner=0):
                    path, headers = credentials[learner]
                    return await client.post(f"{path}/tutor", json={"question": question}, headers=headers)

                self.assertEqual((await ask(a, "First replica")).status_code, 200)
                self.assertEqual((await ask(b, "Second replica")).status_code, 200)
                outcomes = await asyncio.gather(*(ask((a, b)[i % 2], f"Concurrent fixture {i}") for i in range(10)))
                self.assertEqual(sorted(response.status_code for response in outcomes), [200] * 3 + [429] * 7)
                for response in outcomes:
                    if response.status_code == 429:
                        self.assertEqual((response.json()["error_code"], response.headers["Retry-After"]), ("rate_limited", "12"))
                self.assertEqual((await ask(b, "Second learner", learner=1)).status_code, 200)
                path, headers = credentials[0]
                self.assertEqual((await b.post(f"{path}/save_notes", headers=headers,
                                              json={"notes": "Still writable"})).status_code, 200)

        with (patch("axiom.rate_limits._clock_ms", return_value=literal(1_000_000)) as clock,
              patch.object(StudyAssistantHandler, "get_tutoring", return_value="Fixture response") as provider):
            asyncio.run(race())
            self.assertEqual(provider.call_count, 6)
            with database.session() as session:
                self.assertEqual(len(session.scalars(select(Interaction.id)).all()), 6)
            clock.return_value = literal(1_060_000)
            with database.transaction() as lock_holder:
                lock_holder.execute(select(_budgets).order_by(_budgets.c.next_at_ms).limit(1).with_for_update())
                self.assertEqual(prune_expired(second.state.database), 1)
            self.assertEqual(prune_expired(database), 1)

    def test_provider_deadline_is_shared_and_concurrent_shorter_reports_cannot_replace_it(self):
        admin = Database(self.url)
        self.addCleanup(admin.close)
        with admin.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE provider_cooldown_fixture")
        url = self.url.set(database="provider_cooldown_fixture")
        first = Database(url)
        second = Database(url)
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        upgrade_database(first.engine)
        key = cooldowns.provider_key("fixture", "embedding-account")

        def record(database, delay):
            with cooldowns.use_provider_cooldowns(database):
                cooldowns.record(key, wait_ms=delay)

        with patch("axiom.ai.cooldowns.clock_ms", return_value=literal(1_000_000)) as clock:
            with ThreadPoolExecutor(max_workers=2) as threads:
                longer = threads.submit(record, first, 120_000)
                shorter = threads.submit(record, second, 15_000)
                longer.result(timeout=5)
                shorter.result(timeout=5)
            record(second, 10_000)
            self.assertEqual(cooldowns.retry_after(second, key), 120)
            self.assertEqual(cooldowns.retry_after(second, cooldowns.provider_key("fixture", "rerank-account")), 0)
            clock.return_value = literal(1_120_000)
            with cooldowns.use_provider_cooldowns(second):
                self.assertEqual(cooldowns.shared_retry_after(key), 0)


    def test_replicas_serialize_password_changes_and_consume_google_attempt_once(self):
        admin = Database(self.url)
        self.addCleanup(admin.close)
        with admin.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE authentication_fixture")
        config = {"TESTING": True, "SECRET_KEY": "authentication-fixture",
                  "DATABASE_URL": str(self.url.set(database="authentication_fixture")),
                  "AVATAR_FOLDER": str(self.directory / "auth-avatars"),
                  "GOOGLE_CLIENT_ID": "fixture", "GOOGLE_CLIENT_SECRET": "fixture"}
        first, second = [create_app({**config, "UPLOAD_FOLDER": str(self.directory / name)}) for name in ("auth-a", "auth-b")]
        for app in (first, second):
            self.addCleanup(app.state.database.close)

        async def race():
            async with (
                httpx.AsyncClient(transport=httpx.ASGITransport(app=first), base_url="http://localhost") as a,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=second), base_url="http://localhost") as b,
            ):
                await a.get("/register")
                state = first.state.cookies.open(a.cookies["session"])
                credentials = {"username": "learner", "email": "learner@example.test", "password": "fixture-password"}
                registered = await a.post("/api/auth/register", headers={"X-CSRF-Token": state["csrf_token"]}, json=credentials)
                self.assertEqual(registered.status_code, 200)
                await a.get("/profile")
                cookie = a.cookies["session"]
                state = first.state.cookies.open(cookie)
                headers = {"Cookie": f"session={cookie}", "X-CSRF-Token": state["csrf_token"]}
                change = {"current_password": "fixture-password", "new_password": "fixture-replacement"}
                changes = await asyncio.gather(*(client.post("/api/auth/update_profile", headers=headers, json=change)
                                                 for client in (a, b)))
                self.assertEqual(sorted(response.status_code for response in changes), [200, 401])
                self.assertEqual((await b.get("/api/user/stats", headers=headers)).status_code, 401)

                a.cookies.clear()
                start = await a.get("/auth/google")
                state = parse_qs(urlsplit(start.headers["Location"]).query)["state"][0]
                headers = {"Cookie": f"session={a.cookies['session']}"}
                params = {"code": "fixture", "state": state}
                identity = ("google-fixture", "google@example.test", "Fixture")
                with patch("axiom.services.google_login.fetch_identity", return_value=identity) as exchange:
                    callbacks = await asyncio.gather(*(client.get("/auth/google/callback", headers=headers, params=params)
                                                       for client in (a, b)))
                    self.assertEqual(sorted(response.headers["Location"] for response in callbacks), ["/dashboard", "/login"])
                    exchange.assert_called_once()

        asyncio.run(race())


    def test_capacity_is_rechecked_after_concurrent_uploads_on_separate_replicas(self):
        admin = Database(self.url)
        self.addCleanup(admin.close)
        with admin.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("CREATE DATABASE ingestion_admission_fixture")
        upload_dir = self.directory / "shared-admission-uploads"
        config = {"TESTING": True, "SECRET_KEY": "ingestion-admission-fixture", "UPLOAD_FOLDER": str(upload_dir),
                  "AVATAR_FOLDER": str(self.directory / "admission-avatars"), "AXIOM_INGESTION_MAX_JOBS": 1,
                  "DATABASE_URL": str(self.url.set(database="ingestion_admission_fixture"))}
        apps = [create_app(config), create_app(config)]
        for app in apps:
            self.addCleanup(app.state.database.close)

        headers = []
        paths = []
        with apps[0].state.database.transaction() as db:
            for i, app in enumerate(apps):
                learner = User(username=f"learner-{i}", email=f"learner-{i}@example.test", password="fixture")
                study = StudySession(user=learner, content_type="text")
                db.add(study)
                db.flush()
                state = {}
                issue(db, state, learner.id)
                state["csrf_token"] = "fixture"
                cookie = app.state.cookies.serializer.dumps(state)
                headers.append({"Cookie": f"session={cookie}", "X-CSRF-Token": "fixture", "Prefer": "respond-async"})
                paths.append(f"/api/session/{study.sid}/upload_doc")

        barrier = Barrier(2)
        put = LocalObjectStore.put_file

        def stage_together(storage, key, path):
            put(storage, key, path)
            barrier.wait(timeout=5)

        async def post(app, path, request_headers):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
                return await client.post(path, headers=request_headers, files={"file": ("notes.txt", b"fixture")})

        async def run():
            return await asyncio.gather(*(post(*arguments) for arguments in zip(apps, paths, headers, strict=True)))

        with patch.object(LocalObjectStore, "put_file", stage_together):
            accepted, rejected = sorted(asyncio.run(run()), key=lambda response: response.status_code)
        self.assertEqual(accepted.status_code, 202)
        self.assertEqual((rejected.status_code, rejected.json()["error_code"], rejected.headers["Retry-After"]),
                         (503, "ingestion_queue_full", "5"))
        snapshot = jobs.queue_status(apps[1].state.database)
        self.assertEqual((snapshot["queued_ready"], snapshot["active_input_bytes"]), (1, len(b"fixture")))
        self.assertEqual([path.name for path in (upload_dir / ".ingestion").iterdir()],
                         [f"{accepted.json()['job_id']}.source"])


def main():
    environment = {key: value for key, value in os.environ.items() if not key.startswith("AXIOM_S3_")}
    environment["PYTHON_DOTENV_DISABLED"] = "1"
    with (
        patch.dict(os.environ, environment, clear=True),
        temporary_postgres() as (directory, url),
        patch.object(socket.socket, "connect", side_effect=AssertionError("Unexpected network connection")),
        patch.object(socket.socket, "connect_ex", side_effect=AssertionError("Unexpected network connection")),
    ):
        suite = unittest.TestSuite(PostgresTests(method, directory, url)
                                   for method in unittest.defaultTestLoader.getTestCaseNames(PostgresTests))
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return not result.wasSuccessful()


if __name__ == "__main__":
    raise SystemExit(main())
