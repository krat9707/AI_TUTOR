"""Rehearse a database and media cutover using synthetic data."""

import argparse
import base64
import io
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import unittest
import wave
from contextlib import ExitStack, closing, contextmanager, redirect_stdout
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from httpx import Cookies
from pypdf import PdfWriter
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from axiom import create_app
from axiom.database import Database, database_url
from axiom.migrations import LATEST_VERSION, schema_version, upgrade_database
from axiom.migrations.transfer import copy_sqlite
from axiom.models import IngestionJob, StudySession, User, utc_now
from axiom.services import jobs
from axiom.storage import LocalObjectStore, SourceSpool, make_storage
from axiom.storage_audit import audit_storage
from axiom.storage_transfer import copy_referenced, main as transfer_media
from axiom.worker import process_once
from http_fixture import CSRFClient
from scripts.media_fixture import wav_fixture
from scripts.postgres_fixture import temporary_postgres


OWNER = {"username": "learner", "email": "learner@example.test", "password": "fixture-password"}
SECRET = "cutover-rehearsal-signing-key"
RECOVERY_SECRET = "recovery-rehearsal-signing-key"
HOSTED_SOURCE = "axiom_rehearsal_source"
HOSTED_RESTORE = "axiom_rehearsal_restore"
THREAD = "cutover-fixture-thread"
SUMMARY = "The lesson **summary**."
TUTOR_REPLY = "Try an **inverse operation**."
PDF_TEXT = "Find a common denominator."
AUDIO_TEXT = "Sound travels through a medium."
TEXT = "Read the question before calculating."
YOUTUBE_CHUNK = {"start": 2.4, "text": "Balance both sides of the equation."}
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOosXoLAALZAaQGKdQKAAAAAElFTkSuQmCC"
OCR = {"pages": [{"index": 0, "markdown": PDF_TEXT, "images": [{"image_base64": PIXEL}]}]}
ANNOTATIONS = [{"id": 7, "page": 1, "color": "yellow", "text": "denominator",
                "rects": [{"x": 0.12, "y": 0.32, "w": 0.18, "h": 0.04}]}]


def pdf_fixture():
    output = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(400, 460)
    writer.write(output)
    return output.getvalue()


def deny_network(*args, **kwargs):
    raise AssertionError("External network connections are disabled during the rehearsal")


class CutoverRehearsal(unittest.TestCase):
    def __init__(self, root, postgres, s3, *, recordings, recording_mib, hosted=False):
        super().__init__("runTest")
        self.root = root
        self.postgres = postgres
        self.hosted = hosted
        self.s3 = s3
        self.sqlite_path = root / "original.db"
        self.sqlite = database_url(None, self.sqlite_path)
        self.original_uploads = root / "original-uploads"
        self.original_avatars = root / "original-avatars"
        self.live_bucket = self.make_bucket("axiom-rehearsal-live") if s3 else {}
        self.recovery_bucket = self.make_bucket("axiom-rehearsal-restore") if s3 else {}
        self.live_uploads = root / "web-cache"
        self.session_ids = {}
        self.avatar_bytes = base64.b64decode(PIXEL)
        self.pdf = pdf_fixture()
        self.audio = wav_fixture(frames=800)
        self.new_audio = wav_fixture(1, frames=800)
        self.replacement_audio = wav_fixture(2, frames=800)
        self.note = "Réviser l’équation avant le test."
        self.new_note = "A note saved after switching to PostgreSQL."
        self.recordings = recordings
        self.recording_mib = recording_mib
        self.report = {"media_backend": "s3" if s3 else "local", "additional_recordings": recordings,
                       "additional_media_bytes": 0, "phases_seconds": {}}

    def make_bucket(self, bucket):
        with closing(self.s3.client("s3")) as s3:
            s3.create_bucket(Bucket=bucket)
        return {"AXIOM_S3_BUCKET": bucket, "AXIOM_S3_PREFIX": "private/axiom"}

    @contextmanager
    def web(self, url, uploads, avatars, bucket=None, *, signing_key=SECRET):
        app = create_app({
            "AXIOM_ENV": "development", "TESTING": False, "SECRET_KEY": signing_key,
            "DATABASE_URL": url.render_as_string(hide_password=False), "AXIOM_TRUSTED_HOSTS": ("testserver",),
            "UPLOAD_FOLDER": str(uploads), "AVATAR_FOLDER": str(avatars),
            "AXIOM_S3_BUCKET": "", **(bucket or {}),
        })
        with CSRFClient(app, follow_redirects=False) as client:
            self.assertEqual(client.get("/health/ready").status_code, 200)
            yield client

    def payload(self, response, code=200):
        self.assertEqual(response.status_code, code, response.text)
        return response.json()

    def session_path(self, mode):
        return f"/api/session/{self.session_ids[mode]}"

    def sign_in(self, web):
        web.cookies.clear()
        self.payload(web.post("/api/auth/login", json={"identifier": OWNER["email"], "password": OWNER["password"]}))

    def upload(self, web, mode, filename, contents, *, audio=False):
        endpoint, field = ("upload_audio", "audio") if audio else ("upload_doc", "file")
        return self.payload(web.post(f"{self.session_path(mode)}/{endpoint}", files={field: (filename, contents)},
                                     headers={"Prefer": "respond-async"}), 202)["job_id"]

    def status(self, web, mode, job_id):
        return self.payload(web.get(f"{self.session_path(mode)}/ingestion/{job_id}"))

    def process(self, database, worker_dir, job_id, bucket=None):
        worker_dir.mkdir(parents=True, exist_ok=True)
        with closing(make_storage(worker_dir, bucket or {})) as storage:
            self.assertTrue(process_once(database, str(worker_dir), job_id, storage=storage))

    def seed(self, web, origin):
        self.payload(web.post("/api/auth/register", json=OWNER))
        self.owner_cookies = Cookies(web.cookies)
        self.avatar = self.payload(web.post("/api/auth/upload_avatar",
                                            files={"avatar": ("learner.png", self.avatar_bytes, "image/png")}))["avatar_url"]
        for mode in ("topic", "chat", "pdf", "audio", "text", "youtube"):
            self.session_ids[mode] = self.payload(web.post(
                "/api/session/create", json={"topic": f"Fixture {mode}", "content_type": mode},
            ))["sid"]

        pdf_id = self.upload(web, "pdf", "fractions.pdf", self.pdf)
        audio_id = self.upload(web, "audio", "lecture.wav", self.audio, audio=True)
        youtube_id = self.payload(web.post(f"{self.session_path('youtube')}/add_youtube",
                                           json={"url": "https://youtu.be/Rl0ludWTLxs"}), 202)["job_id"]
        for mode, job_id in (("pdf", pdf_id), ("audio", audio_id), ("youtube", youtube_id)):
            self.process(origin, self.original_uploads, job_id)
            self.assertEqual(self.status(web, mode, job_id)["status"], "succeeded")
        self.payload(web.post(f"{self.session_path('pdf')}/annotations", json={"annotations": ANNOTATIONS}))
        self.payload(web.post(f"{self.session_path('chat')}/thread/{THREAD}/chat",
                              json={"message": "How do I check my work?", "thread_name": "Review", "history": []}))
        self.payload(web.post(f"{self.session_path('topic')}/tutor", json={"question": "Explain the topic."}))
        text_id = self.upload(web, "text", "notes.txt", TEXT.encode("utf-8"))
        return text_id

    def save_study_work(self, web):
        for mode in ("topic", "pdf", "audio", "text", "youtube"):
            path = self.session_path(mode)
            self.payload(web.post(f"{path}/save_notes", json={"notes": self.note}))
            self.assertEqual(self.payload(web.post(f"{path}/summarize"))["result"], SUMMARY)

    def check_media(self, web, mode, expected):
        path = self.session_path(mode)
        filename = self.payload(web.get(f"{path}/data"))["pdf_filename"]
        name = filename.removeprefix(self.session_ids[mode] + "_")
        kind = "audio" if mode == "new-audio" else mode
        url = f"{path}/{kind}/{name}"
        header = web.head(url)
        self.assertEqual((header.status_code, header.headers["content-length"]), (200, str(len(expected))))
        first = web.get(url, headers={"Range": "bytes=0-7"})
        self.assertEqual((first.status_code, first.content), (206, expected[:8]))
        self.assertEqual(first.headers["content-range"], f"bytes 0-7/{len(expected)}")
        full = web.get(url)
        self.assertEqual((full.status_code, full.content), (200, expected))
        return url

    def check_study_work(self, web, *, after_cutover=False):
        self.sign_in(web)
        history = web.get("/history")
        self.assertEqual(history.status_code, 200)
        payload = re.search(r'<script id="history-data" type="application/json">(.*?)</script>', history.text, re.S)
        self.assertIsNotNone(payload)
        spaces = {item["id"]: item["type"] for item in json.loads(payload[1])["spaces"]}
        self.assertEqual(spaces, {sid: mode if mode != "new-audio" else "audio"
                                  for mode, sid in self.session_ids.items() if mode != "new-audio" or after_cutover})
        for mode in ("topic", "pdf", "audio", "text", "youtube"):
            path = self.session_path(mode)
            self.assertEqual(web.get(path.removeprefix("/api")).status_code, 200)
            data = self.payload(web.get(f"{path}/data"))
            self.assertEqual(data["notes"], self.new_note if after_cutover and mode == "topic" else self.note)
            self.assertEqual(data["summary"], SUMMARY)

        profile = web.get("/profile")
        self.assertEqual(profile.status_code, 200)
        self.assertIn("/static/" + self.avatar, profile.text)
        self.assertEqual(web.get("/static/" + self.avatar).content, self.avatar_bytes)
        pdf_url = self.check_media(web, "pdf", self.pdf)
        audio_url = self.check_media(web, "audio", self.audio)
        media_urls = [pdf_url, audio_url]
        if after_cutover:
            media_urls.append(self.check_media(web, "new-audio", self.new_audio))

        pdf_path = self.session_path("pdf")
        self.assertEqual(self.payload(web.get(f"{pdf_path}/annotations"))["annotations"], ANNOTATIONS)
        figures = self.payload(web.get(f"{pdf_path}/ocr_figures"))["figures"]
        self.assertEqual((len(figures), figures[0]["page"], figures[0]["b64"]), (1, 1, PIXEL))
        self.assertEqual(self.payload(web.get(f"{self.session_path('text')}/data"))["doc_count"], 1)
        self.assertEqual(self.payload(web.get(f"{self.session_path('youtube')}/transcript"))["chunks"], [YOUTUBE_CHUNK])
        chat_path = self.session_path("chat")
        chat = web.get(chat_path.removeprefix("/api"))
        self.assertEqual((chat.status_code, chat.headers["location"]), (302, "/chat/" + self.session_ids["chat"]))
        thread = self.payload(web.get(f"{chat_path}/thread/{THREAD}/messages"))["messages"]
        self.assertIn("<strong>inverse operation</strong>", thread[1]["content_html"])
        topic = web.get(self.session_path("topic").removeprefix("/api"))
        topic_data = re.search(r'<script id="study-data" type="application/json">(.*?)</script>', topic.text, re.S)
        self.assertIsNotNone(topic_data)
        self.assertIn("<strong>inverse operation</strong>", json.loads(topic_data[1])["messages"][1]["html"])

        web.cookies.clear()
        self.assertEqual(web.get(pdf_url).status_code, 401)
        self.sign_in(web)
        self.assertEqual(web.get(pdf_url, headers={"Range": "bytes=0-7"}).status_code, 206)
        return media_urls

    def check_ownership(self, web, media_urls, *, existing=False):
        owner_cookies = Cookies(web.cookies)
        web.cookies.clear()
        if existing:
            self.payload(web.post("/api/auth/login", json={"identifier": "other", "password": "fixture-password"}))
        else:
            self.payload(web.post("/api/auth/register", json={
                "username": "other", "email": "other@example.test", "password": "fixture-password",
            }))
        for mode in self.session_ids:
            self.assertEqual(web.get(f"{self.session_path(mode)}/data").status_code, 404)
        for url in media_urls:
            self.assertEqual(web.get(url, headers={"Range": "bytes=0-7"}).status_code, 404)
        web.cookies = owner_cookies

    def pg_tool(self, executable, url, *options):
        connection = {
            "PGHOST": url.host or url.query["host"],
            "PGPORT": str(url.port or url.query.get("port", 5432)),
            "PGUSER": url.username,
        }
        if url.password is not None:
            connection["PGPASSWORD"] = url.password
        for setting in ("hostaddr", "sslmode", "sslrootcert"):
            if setting in url.query:
                connection[f"PG{setting.upper()}"] = url.query[setting]
        subprocess.run([executable, "--no-password", "--dbname", url.database, *options],
                       check=True, env={**os.environ, **connection})

    @contextmanager
    def measure(self, phase):
        start = perf_counter()
        yield
        self.report["phases_seconds"][phase] = round(perf_counter() - start, 3)

    def seed_recovery_volume(self, database, storage):
        if not self.recordings:
            return []
        media = self.root / "bulk-recording.wav"
        keys = []
        with database.transaction() as db:
            user = User(username="recovery-volume", email="recovery-volume@example.test", password="fixture-only")
            for index in range(self.recordings):
                study = StudySession(user=user, content_type="audio", topic=f"Synthetic recording {index + 1}",
                                     raw_text="A synthetic transcript for the recovery-volume rehearsal.")
                db.add(study)
                db.flush()
                study.pdf_filename = f"{study.sid}_recording.wav"
                with wave.open(str(media), "wb") as wav:
                    wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    block = (index % 32768).to_bytes(2, "little") * (512 * 1024)
                    for _ in range(self.recording_mib):
                        wav.writeframesraw(block)
                storage.put_file(study.pdf_filename, media)
                keys.append(study.pdf_filename)
                self.report["additional_media_bytes"] += media.stat().st_size
        return keys

    def runTest(self):
        origin = self.enterContext(closing(Database(self.sqlite)))
        primary = self.enterContext(closing(Database(self.postgres)))
        recovery_url = self.postgres.set(database=HOSTED_RESTORE if self.hosted else "axiom_recovery")
        if self.hosted:
            for url in (self.postgres, recovery_url):
                with closing(Database(url)) as database, database.engine.connect() as connection:
                    self.assertEqual(connection.exec_driver_sql("SELECT current_database()").scalar_one(), url.database)
                    self.assertFalse(connection.exec_driver_sql(
                        "SELECT EXISTS (SELECT FROM information_schema.schemata "
                        "WHERE schema_name NOT IN ('public', 'information_schema') AND left(schema_name, 3) <> 'pg_') "
                        "OR EXISTS (SELECT FROM pg_class WHERE relnamespace = 'public'::regnamespace)"
                    ).scalar_one(), f"Rehearsal database {url.database} must be empty")
        upgrade_database(origin.engine)
        schema = "public" if self.s3 else self.postgres.username
        if not self.s3:
            # Mirror Azure staging's role-owned schema and default search path.
            with primary.engine.begin() as connection:
                connection.exec_driver_sql("CREATE SCHEMA AUTHORIZATION CURRENT_USER")
        upgrade_database(primary.engine)
        with primary.engine.connect() as connection:
            self.report["postgresql"] = connection.exec_driver_sql("SHOW server_version").scalar_one()
            self.report["database_schema"] = connection.exec_driver_sql("SELECT current_schema()").scalar_one()
            self.assertEqual(self.report["database_schema"], schema)
        self.report["schema_version"] = LATEST_VERSION

        with self.web(self.sqlite, self.original_uploads, self.original_avatars) as web:
            text_id = self.seed(web, origin)
        with self.assertRaisesRegex(RuntimeError, "Drain active ingestion jobs"):
            copy_sqlite(self.sqlite_path, primary)
        self.process(origin, self.original_uploads, text_id)
        with self.web(self.sqlite, self.original_uploads, self.original_avatars) as web:
            web.cookies.update(self.owner_cookies)
            self.save_study_work(web)

        sqlite_backup = self.root / "pre-cutover.db"
        with closing(sqlite3.connect(self.sqlite_path)) as source, closing(sqlite3.connect(sqlite_backup)) as backup:
            source.backup(backup)
        original_media = LocalObjectStore(self.original_uploads)
        live = self.enterContext(closing(make_storage(self.live_uploads, self.live_bucket)))
        with self.measure("import_sqlite_and_media"):
            self.assertEqual(copy_sqlite(sqlite_backup, primary), {"user": 1, "study_session": 6, "interaction": 7, "ingestion_job": 4})
            self.assertEqual(copy_referenced(primary, original_media, live), {"media": 3, "staged": 0})

        with self.web(self.postgres, self.live_uploads, self.original_avatars, self.live_bucket) as web:
            web.cookies = Cookies(self.owner_cookies)
            self.assertEqual(web.get("/api/user/stats").status_code, 401)
            media_urls = self.check_study_work(web)
            self.check_ownership(web, media_urls)
        with self.web(database_url(None, sqlite_backup), self.original_uploads, self.original_avatars) as web:
            self.check_study_work(web)
        print("Cutover and pre-write rollback reopened all six modes and verified owner access.", flush=True)

        with self.web(self.postgres, self.live_uploads, self.original_avatars, self.live_bucket) as web:
            self.sign_in(web)
            self.payload(web.post(f"{self.session_path('topic')}/save_notes", json={"notes": self.new_note}))
            pre_backup_cookies = Cookies(web.cookies)
            self.session_ids["new-audio"] = self.payload(web.post(
                "/api/session/create", json={"topic": "Post-cutover recording", "content_type": "audio"},
            ))["sid"]
            worker_dir = self.root / "worker-cache" if self.s3 else self.live_uploads
            new_id = self.upload(web, "new-audio", "new.wav", self.new_audio, audio=True)
            self.process(primary, worker_dir, new_id, self.live_bucket)
            self.assertEqual(self.status(web, "new-audio", new_id)["status"], "succeeded")
            active_id = self.upload(web, "audio", "replacement.wav", self.replacement_audio, audio=True)
            # Simulate a worker exiting after its claim commits but before media publication.
            interrupted = jobs.claim(primary, active_id)
            self.assertIsNotNone(interrupted)
            self.assertEqual(self.status(web, "audio", active_id)["status"], "running")

        bulk_keys = self.seed_recovery_volume(primary, live)
        expected = {"media": 4 + self.recordings, "staged": 1}
        backup_dir = self.root / "post-cutover-backup"
        backup_dir.mkdir(mode=0o700)
        archive = backup_dir / "database.dump"
        archive_media = LocalObjectStore(backup_dir / "media")
        with self.measure("backup"):
            self.pg_tool("pg_dump", self.postgres, "--format=custom", "--no-owner", "--no-privileges", "--file", archive)
            self.report["archived_objects"] = copy_referenced(primary, live, archive_media)
            self.assertEqual(self.report["archived_objects"], expected)
            saved_avatars = shutil.copytree(self.original_avatars, backup_dir / "avatars")
        self.report["database_dump_bytes"] = archive.stat().st_size

        with self.web(self.postgres, self.live_uploads, self.original_avatars, self.live_bucket) as web:
            web.cookies = Cookies(pre_backup_cookies)
            self.payload(web.post("/api/auth/logout"))
            self.assertEqual(web.get("/api/user/stats").status_code, 401)

        restored = self.enterContext(closing(make_storage(self.root / "restored-web", self.recovery_bucket)))
        with self.measure("restore"):
            if not self.hosted:
                with primary.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                    connection.exec_driver_sql("CREATE DATABASE axiom_recovery")
            self.pg_tool("pg_restore", recovery_url, "--single-transaction", "--exit-on-error", "--no-owner", "--no-privileges", archive)
            recovered = self.enterContext(closing(Database(recovery_url)))
            self.assertEqual(schema_version(recovered.engine), LATEST_VERSION)
            with recovered.engine.connect() as connection:
                self.assertEqual(connection.exec_driver_sql("SELECT current_schema()").scalar_one(),
                                 self.report["database_schema"])
            self.assertEqual(copy_referenced(recovered, archive_media, restored), expected)
            restored_avatars = shutil.copytree(saved_avatars, self.root / "restored-avatars")
        with self.measure("verify_restored_workspaces"):
            with self.web(recovery_url, self.root / "restored-web", restored_avatars, self.recovery_bucket,
                          signing_key=RECOVERY_SECRET) as web:
                web.cookies = Cookies(pre_backup_cookies)
                self.assertEqual(web.get("/api/user/stats").status_code, 401)
                media_urls = self.check_study_work(web, after_cutover=True)
                self.check_ownership(web, media_urls, existing=True)
                self.assertEqual(self.status(web, "audio", active_id)["status"], "running")
            for key in bulk_keys:
                self.assertEqual(restored.stat(key).size, 44 + self.recording_mib * 1024 * 1024)
            audit = audit_storage(recovered, restored, minimum_age=timedelta(days=1))
            self.assertEqual(audit["integrity_errors"], 0)
            self.assertEqual((audit["media_found"], audit["inputs_found"]), (expected["media"], expected["staged"]))

        # Keep PostgreSQL after accepting writes. Switch media to a verified local copy during recovery.
        fallback_dir = self.root / "recovered-local-media"
        fallback = LocalObjectStore(fallback_dir)
        if self.s3:
            arguments = ["storage_transfer", "--restore-to", str(fallback_dir)]
            config = {"DATABASE_URL": str(recovery_url), "AXIOM_UPLOAD_DIR": str(self.root / "restored-web"),
                      "AXIOM_ENV": "development", **self.recovery_bucket}
            transfer_output = io.StringIO()
            with (patch.object(sys, "argv", arguments), patch.dict(os.environ, config), redirect_stdout(transfer_output)):
                transfer_media()
            self.assertIn(f"Verified {expected['media']} media objects and 1 active job inputs.", transfer_output.getvalue())
        else:
            self.assertEqual(copy_referenced(recovered, restored, fallback), expected)
        with self.web(recovery_url, fallback_dir, restored_avatars, signing_key=RECOVERY_SECRET) as web:
            self.check_study_work(web, after_cutover=True)
            with recovered.transaction() as connection:
                connection.get(IngestionJob, active_id).lease_until = utc_now() - timedelta(seconds=1)
            self.process(recovered, fallback_dir, active_id)
            self.assertFalse(jobs.complete(recovered, interrupted, lambda _: self.fail("Stale worker published"), "{}"))
            status = self.status(web, "audio", active_id)
            self.assertEqual((status["status"], status["attempts"]), ("succeeded", 2))
            self.check_media(web, "audio", self.replacement_audio)
        with self.assertRaises(FileNotFoundError):
            fallback.stat(SourceSpool.key(active_id))
        print("Restored a PostgreSQL dump, media and avatars. Local media fallback preserved new writes and recovered the interrupted job.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--recordings", type=int, default=0, help="Extra synthetic recordings loaded before backup")
    parser.add_argument("--recording-mib", type=int, default=1, help="MiB of WAV data per extra recording")
    parser.add_argument("--media-backend", choices=("s3", "local"), default="s3",
                        help="Use a simulated private bucket or the Azure-style shared disk and role-owned schema")
    parser.add_argument("--report", type=Path, help="Write measurements and backup counts as JSON after a successful run")
    parser.add_argument("--hosted", action="store_true", help="Read the dedicated PostgreSQL source URL from stdin")
    args = parser.parse_args()
    if args.recordings < 0 or not 1 <= args.recording_mib <= 25:
        parser.error("Use a nonnegative recording count and a recording size between 1 and 25 MiB")
    hosted_url = None
    if args.hosted:
        try:
            hosted_url = make_url(sys.stdin.readline().strip())
        except (ValueError, ArgumentError):
            parser.error("Supply a PostgreSQL source URL on stdin")
        if (args.media_backend != "local" or hosted_url.get_backend_name() != "postgresql"
                or hosted_url.database != HOSTED_SOURCE or not hosted_url.host
                or hosted_url.query.get("sslmode") != "verify-full"):
            parser.error(f"Hosted rehearsal requires local media, verified TLS, and the {HOSTED_SOURCE} database")
    environment = {name: value for name, value in os.environ.items()
                   if not name.startswith(("AXIOM_", "AWS_", "DB_", "PG"))}
    environment.update(PYTHON_DOTENV_DISABLED="1", GROQ_API_KEY="fixture-only")
    with (
        patch.dict(os.environ, environment, clear=True),
        ExitStack() as storage_context,
        patch.object(socket.socket, "connect", deny_network),
        patch.object(socket.socket, "connect_ex", deny_network),
        patch("axiom.ai.retrieval.embedding_models", return_value={}),
        patch("axiom.services.document_ingestion.ocr_pdf", return_value=OCR),
        patch("axiom.services.audio_ingestion.transcribe_audio", return_value=AUDIO_TEXT),
        patch("axiom.services.youtube._fetch_yt_transcript",
              return_value=({"content": [{"offset": 2400, "text": YOUTUBE_CHUNK["text"]}]}, "pool")),
        patch("axiom.services.youtube._fetch_title", return_value="Fixture lecture"),
        patch("axiom.ai.assistant.StudyAssistantHandler.summarize_content", return_value=SUMMARY),
        patch("axiom.ai.assistant.StudyAssistantHandler.get_tutoring", return_value=TUTOR_REPLY),
    ):
        if hosted_url is None:
            root, postgres = storage_context.enter_context(temporary_postgres())
        else:
            root = Path(storage_context.enter_context(TemporaryDirectory(prefix="axiom-hosted-rehearsal-")))
            postgres = hosted_url
        session = None
        if args.media_backend == "s3":
            import boto3
            from moto import mock_aws

            storage_context.enter_context(mock_aws())
            session = boto3.Session(aws_access_key_id="fixture", aws_secret_access_key="fixture", region_name="us-east-1")
            storage_context.enter_context(patch("boto3.client", side_effect=session.client))
        test = CutoverRehearsal(root, postgres, session, recordings=args.recordings,
                                recording_mib=args.recording_mib, hosted=args.hosted)
        passed = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([test])).wasSuccessful()
        if passed:
            report = json.dumps(test.report, indent=2)
            if args.report:
                args.report.write_text(report + "\n", encoding="utf-8")
            else:
                print(report)
        return not passed


if __name__ == "__main__":
    raise SystemExit(main())
