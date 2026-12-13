"""ASGI HTTP, authentication, and cross-account regression tests."""

import asyncio
import base64
import json
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlalchemy import text

from axiom import create_app
from axiom.ai.assistant import StudyAssistantHandler
from axiom.models import IngestionJob, Interaction, StudySession, SupadataCredential, User
from axiom.services import jobs
from axiom.services.provider_credentials import stored_supadata_key
from axiom.storage import SOURCE_PREFIX
from axiom.worker import process_once
from http_fixture import session_cookie
from scripts.media_fixture import wav_fixture


class ASGITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        key = base64.urlsafe_b64encode(b"x" * 32).decode("ascii")
        self.enterContext(patch.dict(os.environ, {"AXIOM_CREDENTIAL_KEY": key}))
        self.config = {
            "TESTING": True, "AXIOM_ENV": "production", "SECRET_KEY": "fixture-only-" * 3,
            "AXIOM_TRUSTED_HOSTS": ("axiom.example.test",), "MAX_CONTENT_LENGTH": 512,
            "AXIOM_UPLOAD_CONCURRENCY": 1,
            "DATABASE_URL": f"sqlite:///{directory / 'fixture.db'}",
            "UPLOAD_FOLDER": str(directory / "uploads"),
            "AVATAR_FOLDER": str(directory / "avatars"),
        }
        app = self.asgi = create_app(self.config)
        self.database = app.state.database
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.base_url = "https://axiom.example.test"
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=self.base_url,
        ))

    def credentials(self, account):
        token = "fixture-csrf-token"
        signed = session_cookie(self.asgi, account.id, token)
        return {"Cookie": f"session={signed}", "X-CSRF-Token": token}

    async def test_health_checks_and_trusted_hosts(self):
        for path, expected in (("/health/live", "ok"), ("/health/ready", "ready")):
            for host in ("axiom.example.test:443", "untrusted.example.test", ""):
                actual = await self.client.get(path, headers={"Host": host})
                if host == "axiom.example.test:443":
                    self.assertEqual((actual.status_code, actual.json()), (200, {"status": expected}))
                else:
                    self.assertEqual((actual.status_code, actual.json()), (400, {"error": "Untrusted host"}))
                self.assertEqual(actual.headers["cache-control"], "private, no-store")
                self.assertEqual(actual.headers["x-content-type-options"], "nosniff")
                self.assertIn("max-age", actual.headers["strict-transport-security"])
            head = await self.client.head(path)
            self.assertEqual((head.status_code, head.content), (200, b""))

        asset = await self.client.get("/static/js/api.js")
        self.assertEqual(asset.status_code, 200)
        self.assertEqual(asset.headers["x-content-type-options"], "nosniff")
        bad_host = {"Host": "untrusted.example.test"}
        self.assertEqual((await self.client.get("/static/js/api.js", headers=bad_host)).status_code, 400)
        self.assertEqual((await self.client.get("/login", headers=bad_host)).status_code, 400)

        with self.database.engine.begin() as connection:
            connection.execute(text("UPDATE axiom_schema_version SET version = 0"))
        response = await self.client.get("/health/ready")
        self.assertEqual((response.status_code, response.json()), (503, {"status": "unavailable"}))
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)

    async def test_registration_accepts_csrf_from_page_and_limits_body(self):
        registration = {"username": "fixture", "email": "fixture@example.test", "password": "fixture-password"}
        anonymous = await self.client.post("/api/auth/register", json=registration)
        self.assertEqual(anonymous.status_code, 403)
        page = await self.client.get("/register")
        csrf = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.text).group(1)
        headers = {"X-CSRF-Token": csrf, "Content-Type": "application/json"}
        body = json.dumps(registration).encode()

        async def stream(data):
            yield data[:16]
            yield data[16:]

        large = await self.client.post("/api/auth/register", content=stream(body + b" " * 512), headers=headers)
        self.assertEqual(large.status_code, 413)
        accepted = await self.client.post("/api/auth/register", content=stream(body.ljust(512)), headers=headers)
        self.assertEqual(accepted.status_code, 200)
        for attribute in ("Secure", "HttpOnly", "SameSite=lax"):
            self.assertIn(attribute, accepted.headers["set-cookie"])
        self.assertIn("Study History", (await self.client.get("/history")).text)

    async def test_account_routes_preserve_cookie_and_saved_preferences(self):

        async def csrf(path):
            page = await self.client.get(path)
            token = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.text).group(1)
            return {"X-CSRF-Token": token}

        registration = {"username": "learner", "email": "learner@example.test", "password": "fixture-password"}
        response = await self.client.post("/api/auth/register", json=registration, headers=await csrf("/register"))
        self.assertEqual(response.json(), {"ok": True, "redirect": "/dashboard"})
        headers = await csrf("/dashboard")
        self.assertEqual((await self.client.get("/api/user/stats")).json(), {
            "recent": [], "total_interactions": 0, "total_sessions": 0,
        })
        created = await self.client.post("/api/session/create", json={"topic": "Geometry"}, headers=headers)
        self.assertEqual(created.status_code, 200)
        self.assertEqual((await self.client.get("/api/user/stats")).json()["total_sessions"], 1)
        updated = await self.client.post("/api/auth/update_profile", json={"full_name": "Fixture Learner"},
                                         headers=headers)
        self.assertEqual(updated.status_code, 200)
        model = await self.client.post("/api/user/model", json={"model_id": "openrouter_free"}, headers=headers)
        self.assertTrue(model.json().get("ok"), model.text)
        self.assertTrue((await self.client.get("/api/user/models")).json()["models"])
        key = await self.client.post("/api/user/supadata_key", json={"key": " fixture-only "}, headers=headers)
        self.assertEqual(key.json(), {"ok": True})

        bad_avatar = await self.client.post("/api/auth/upload_avatar", headers=headers,
                                            files={"avatar": ("avatar.png", b"not an image", "image/png")})
        self.assertEqual(bad_avatar.status_code, 415)
        image = b"\x89PNG\r\n\x1a\n" + b"synthetic avatar"
        avatar = await self.client.post("/api/auth/upload_avatar", headers=headers,
                                        files={"avatar": ("avatar.png", image, "image/png")})
        self.assertTrue(avatar.json().get("ok"), avatar.text)
        stored = Path(self.config["AVATAR_FOLDER"]) / Path(avatar.json()["avatar_url"]).name
        self.assertEqual(stored.read_bytes(), image)
        with self.database.session() as db:
            learner = db.query(User).one()
            self.assertEqual((learner.full_name, learner.avatar_url), ("Fixture Learner", avatar.json()["avatar_url"]))
            self.assertNotIn(b"fixture-only", db.get(SupadataCredential, learner.id).ciphertext)
            self.assertEqual(stored_supadata_key(db, learner), "fixture-only")
            self.assertEqual(db.query(StudySession).one().provider, "openrouter")

        self.assertEqual((await self.client.post("/api/auth/logout", headers=headers)).status_code, 200)
        self.assertEqual((await self.client.get("/api/user/stats")).status_code, 401)
        self.assertEqual((await self.client.get("/api/doc-models")).status_code, 200)
        signed_in = await self.client.post("/api/auth/login", headers=await csrf("/login"),
                                           json={"identifier": "learner", "password": registration["password"]})
        self.assertEqual(signed_in.json(), {"ok": True, "redirect": "/dashboard"})
        self.assertEqual((await self.client.get("/api/user/stats")).status_code, 200)

    async def test_native_google_sign_in_consumes_state_and_persists_identity(self):
        self.asgi.state.config.update(GOOGLE_CLIENT_ID="fixture-client", GOOGLE_CLIENT_SECRET="fixture-secret")
        self.asgi.state.config["GOOGLE_REDIRECT_URI"] = f"{self.base_url}/auth/google/callback"


        with (
            patch("axiom.services.google_login.requests.post", return_value=Mock(
                status_code=200, json=lambda: {"access_token": "fixture-token"},
            )) as exchange,
            patch("axiom.services.google_login.requests.get", return_value=Mock(
                status_code=200, json=lambda: {"sub": "fixture-google", "email": "fixture@example.test",
                                       "email_verified": True, "name": "Fixture Student"},
            )),
        ):
            start = await self.client.get("/auth/google")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            self.assertEqual(query["code_challenge_method"], ["S256"])
            invalid = await self.client.get("/auth/google/callback", params={"code": "fixture", "state": "wrong"})
            self.assertEqual(invalid.headers["location"], "/login")
            exchange.assert_not_called()
            start = await self.client.get("/auth/google")
            query = parse_qs(urlsplit(start.headers["location"]).query)
            callback = {"code": "fixture", "state": query["state"][0]}
            result = await self.client.get("/auth/google/callback", params=callback)
            self.assertEqual(result.headers["location"], "/dashboard")
            self.assertIn("Secure", result.headers["set-cookie"])
            self.assertTrue(exchange.call_args.kwargs["data"]["code_verifier"])
            self.assertEqual((await self.client.get("/api/user/stats")).status_code, 200)
            replay = await self.client.get("/auth/google/callback", params=callback)
            self.assertEqual(replay.headers["location"], "/login")
            exchange.assert_called_once()
            with self.database.session() as db:
                self.assertEqual(db.query(User).one().google_id, "fixture-google")

    async def test_native_media_ranges_and_source_ownership(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            intruder = User(username="reader", email="reader@example.test", password="fixture-hash")
            audio = StudySession(user=owner, content_type="audio", topic="Untitled")
            pdf = StudySession(user=owner, content_type="pdf", sid="fixture-pdf", pdf_filename="fixture-pdf_lesson.pdf")
            db.add_all([audio, pdf, intruder])
        uploads = Path(self.config["UPLOAD_FOLDER"])
        (uploads / pdf.pdf_filename).write_bytes(b"%PDF-fixture")
        (uploads / f"{pdf.sid}_figures.json").write_text('[{"page": 1}]')
        audio_source = wav_fixture()
        path = f"/api/session/{audio.sid}"
        pdf_path = "/api/session/fixture-pdf"
        headers = self.credentials(owner)
        other_headers = self.credentials(intruder)


        with (
            patch("axiom.services.audio_ingestion.transcribe_audio", return_value="A saved transcript") as transcribe,
        ):
            files = {"audio": ("recording.wav", audio_source, "audio/wav")}
            rejected = await self.client.post(f"{path}/upload_audio", files=files, headers=other_headers)
            self.assertEqual(rejected.status_code, 404)
            transcribe.assert_not_called()
            for _ in range(2):
                submitted = await self.client.post(f"{path}/upload_audio", files=files, data={"title": "Lecture"},
                                                   headers=headers)
                self.assertEqual(submitted.status_code, 202, submitted.text)
                self.assertTrue(process_once(self.database, str(uploads), submitted.json()["job_id"]))
                status = await self.client.get(submitted.headers["Location"], headers=headers)
                self.assertEqual(status.json()["status"], "succeeded")
            transcribe.assert_called_once_with(audio_source, "recording.wav")
            audio_url = status.json()["result"]["audio_url"]
            audio_range = await self.client.get(audio_url, headers={**headers, "Range": "bytes=2-5"})
            self.assertEqual((audio_range.status_code, audio_range.content), (206, audio_source[2:6]))
            self.assertEqual(audio_range.headers["content-range"], f"bytes 2-5/{len(audio_source)}")
            denied = await self.client.get(audio_url, headers={**other_headers, "Range": "bytes=0-1"})
            self.assertEqual(denied.status_code, 404)

            pdf_range = await self.client.get(f"{pdf_path}/pdf/lesson.pdf", headers={**headers, "Range": "bytes=0-4"})
            self.assertEqual((pdf_range.status_code, pdf_range.content), (206, b"%PDF-"))
            self.assertEqual(pdf_range.headers["content-type"], "application/pdf")
            head = await self.client.head(f"{pdf_path}/pdf/lesson.pdf", headers=headers)
            self.assertEqual((head.status_code, head.content), (200, b""))
            figures = await self.client.get(f"{pdf_path}/ocr_figures", headers=headers)
            self.assertEqual(figures.json(), {"ok": True, "figures": [{"page": 1}]})
            with self.database.session() as db:
                saved = db.get(StudySession, audio.id)
                self.assertEqual((saved.topic, saved.raw_text), ("Lecture", "A saved transcript"))

    async def test_upload_validation_preserves_the_previous_source(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            study = StudySession(user=owner, topic="Existing source", content_type="text", raw_text="Keep these notes")
            db.add(study)

        path = f"/api/session/{study.sid}"
        headers = self.credentials(owner)
        multipart = {**headers, "Content-Type": "multipart/form-data; boundary=fixture"}
        unfinished = (b'--fixture\r\nContent-Disposition: form-data; name="file"; filename="valid.txt"\r\n\r\n'
                      b'Accepted-looking text\r\n--fixture\r\nContent-Disposition: form-data; name="note"\r\n\r\npending')
        invalid_form = await self.client.post(f"{path}/upload_doc", content=unfinished, headers=multipart)
        self.assertEqual(invalid_form.status_code, 400)

        with patch("axiom.services.audio_ingestion.transcribe_audio") as provider:
            mislabelled = await self.client.post(f"{path}/upload_audio", headers=headers,
                                                files={"audio": ("renamed.wav", b"plain text", "audio/wav")})
            self.assertEqual((mislabelled.status_code, mislabelled.json()["error_code"]), (415, "invalid_audio_format"))
            provider.assert_not_called()

        partial = wav_fixture()
        with patch("axiom.asgi.AUDIO_UPLOAD_LIMIT", len(partial) - 1):
            over_limit = await self.client.post(f"{path}/upload_audio", headers=headers, files={"audio": ("valid.wav", partial)})
        self.assertEqual(over_limit.status_code, 413)

        self.assertEqual(list(self.asgi.state.storage.listed(SOURCE_PREFIX)), [])
        with self.database.session() as db:
            self.assertEqual(db.query(IngestionJob).count(), 0)
            self.assertEqual(db.get(StudySession, study.id).raw_text, "Keep these notes")

    async def test_busy_upload_rejects_new_bodies_and_releases_the_slot(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            study = StudySession(user=owner, topic="Concurrent requests", content_type="text")
            db.add(study)

        path = f"/api/session/{study.sid}"
        headers = self.credentials(owner)
        multipart = {**headers, "Content-Type": "multipart/form-data; boundary=fixture"}
        entered = asyncio.Event()
        release = asyncio.Event()

        async def held_body():
            entered.set()
            yield b'--fixture\r\nContent-Disposition: form-data; name="file"; filename="first.txt"\r\n\r\nFirst lesson'
            await release.wait()
            yield b"\r\n--fixture--\r\n"

        async def unread_body():
            self.fail("An overloaded upload must not read the request body")
            yield b""

        first = asyncio.create_task(self.client.post(f"{path}/upload_doc", headers=multipart, content=held_body()))
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            busy = await self.client.post(f"{path}/upload_doc", headers=multipart, content=unread_body())
            self.assertEqual((busy.status_code, busy.json()["error_code"], busy.headers["Retry-After"]),
                             (503, "upload_busy", "1"))
            saved = await self.client.post(f"{path}/save_notes", headers=headers, json={"notes": "Still writable"})
            self.assertEqual(saved.status_code, 200)
        finally:
            release.set()
            first_response = await asyncio.wait_for(first, timeout=5)
        self.assertEqual(first_response.status_code, 202)
        retry = await self.client.post(f"{path}/upload_doc", headers=headers, files={"file": ("second.txt", b"Second lesson")})
        self.assertEqual(retry.status_code, 202)

    async def test_native_youtube_import_preserves_timestamps_chapters_and_quota_errors(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            other = User(username="other", email="other@example.test", password="fixture-hash")
            study = StudySession(user=owner, content_type="youtube")
            db.add_all([study, other])
        headers = self.credentials(owner)
        path = f"/api/session/{study.sid}"
        body = {"url": "https://youtu.be/dQw4w9WgXcQ"}


        with (
            patch("axiom.services.youtube._fetch_yt_transcript") as provider,
            patch("axiom.services.youtube._fetch_title", return_value="Recorded lecture"),
            patch.object(StudyAssistantHandler, "run_tutor_prompt") as generate,
        ):
            invalid = await self.client.post(f"{path}/add_youtube", headers=headers,
                                             json={"url": "https://example.test/video"})
            self.assertEqual(invalid.status_code, 400)
            provider.assert_not_called()
            provider.side_effect = RuntimeError("QUOTA_EXHAUSTED")
            limited = await self.client.post(f"{path}/add_youtube", headers=headers, json=body)
            self.assertEqual(limited.status_code, 202)
            provider.assert_not_called()
            job_id = limited.json()["job_id"]
            self.assertTrue(process_once(self.database, self.config["UPLOAD_FOLDER"], job_id))
            status_url = limited.headers["Location"]
            failed = (await self.client.get(status_url, headers=headers)).json()
            self.assertEqual((failed["status"], failed["error_code"], failed["attempts"]),
                             ("failed", "QUOTA_EXHAUSTED", 1))
            denied = await self.client.post(f"{status_url}/retry", headers=self.credentials(other))
            self.assertEqual(denied.status_code, 404)
            key_saved = await self.client.post("/api/user/supadata_key", headers=headers, json={"key": "fixture-key"})
            self.assertEqual(key_saved.status_code, 200)

            provider.side_effect = None
            provider.return_value = {"content": [{"text": "An equation balances both sides.", "offset": 2400}]}, "user"
            retry = await self.client.post(f"{status_url}/retry", headers=headers)
            self.assertEqual(retry.status_code, 202)
            stale_retry = await self.client.post(f"{status_url}/retry", headers=headers)
            self.assertEqual(stale_retry.status_code, 409)
            self.assertTrue(process_once(self.database, self.config["UPLOAD_FOLDER"], retry.json()["job_id"]))
            provider.assert_called_with("dQw4w9WgXcQ", "fixture-key")
            finished = (await self.client.get(retry.headers["Location"], headers=headers)).json()
            self.assertEqual((finished["status"], finished["result"]["key_source"]), ("succeeded", "user"))
            generate.return_value = '[{"title": "Equations", "summary": "Keep both sides equal", "start": 2.4}]'
            generated = await self.client.post(f"{path}/yt_chapters", headers=headers)
            self.assertFalse(generated.json()["cached"])
            self.assertIn("[0:02] An equation balances both sides.", generate.call_args.args[0])
            cached = await self.client.post(f"{path}/yt_chapters", headers=headers)
            self.assertTrue(cached.json()["cached"])
            generate.assert_called_once()
            viewed = await self.client.get(f"{path}/transcript", headers=headers)
            self.assertEqual(viewed.json(), {
                "ok": True, "title": "Recorded lecture", "chapters": generated.json()["chapters"],
                "chunks": [{"text": "An equation balances both sides.", "start": 2.4}],
            })

    async def test_factory_requires_explicit_migration(self):
        from axiom.asgi import create_asgi_app

        path = self.database.engine.url.database + ".unmigrated"
        with self.assertRaisesRegex(RuntimeError, "explicit migration"):
            create_asgi_app({**self.config, "TESTING": False, "AXIOM_ENV": "development",
                             "DATABASE_URL": f"sqlite:///{path}"})
        self.assertFalse(Path(path).exists())

    async def test_session_reads_preserve_saved_data_and_access(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            reader = User(username="reader", email="reader@example.test", password="fixture-hash")
            study = StudySession(user=owner, topic="Géométrie", notes="Réviser les angles",
                                 summary="**Saved summary**", raw_text="Synthetic source", source_generation=2)
            other_study = StudySession(user=owner, topic="Other session")
            db.add_all([reader, study, other_study])
            db.flush()
            job = IngestionJob(id="fixture-job", session_id=study.id, generation=2,
                               status="succeeded", input_name="lecture.txt", input_digest="a" * 64,
                               input_size=16, result_json='{"ok":true,"name":"lecture.txt","chunks":1}')
            db.add(job)

        serializer = self.asgi.state.cookies.serializer

        signed_owner = session_cookie(self.asgi, owner.id)
        owner_cookie = "session=" + signed_owner
        reader_cookie = "session=" + session_cookie(self.asgi, reader.id)
        legacy_cookie = "session=" + serializer.dumps({"user_id": owner.id, "_permanent": True})
        owner_state = serializer.loads(signed_owner)
        with patch("itsdangerous.timed.time.time", return_value=1):
            expired = "session=" + serializer.dumps(owner_state)
        data_path = f"/api/session/{study.sid}/data"
        status_path = f"/api/session/{study.sid}/ingestion/{job.id}"
        wrong_session_path = f"/api/session/{other_study.sid}/ingestion/{job.id}"

        for path in (data_path, status_path):
            for signed_cookie, expected_code in ((owner_cookie, 200), (reader_cookie, 404),
                                                 ("", 401), ("session=invalid", 401),
                                                 (expired, 401), (legacy_cookie, 401)):
                with self.subTest(path=path, code=expected_code):
                    headers = {"Cookie": signed_cookie}
                    actual = await self.client.get(path, headers=headers)
                    self.assertEqual(actual.status_code, expected_code)
                    self.assertEqual(actual.headers["cache-control"], "private, no-store")
                    self.assertEqual(actual.headers["vary"], "Cookie")
                    if signed_cookie == legacy_cookie:
                        self.assertIn("Max-Age=0", actual.headers["set-cookie"])

            allowed = await self.client.head(path, headers={"Cookie": owner_cookie})
            self.assertEqual((allowed.status_code, allowed.content), (200, b""))
            wrong_host = await self.client.get(path, headers={"Cookie": owner_cookie, "Host": "untrusted.example.test"})
            self.assertEqual((wrong_host.status_code, wrong_host.json()), (400, {"error": "Untrusted host"}))

        missing_job = await self.client.get(wrong_session_path, headers={"Cookie": owner_cookie})
        self.assertEqual((missing_job.status_code, missing_job.json()), (404, {"ok": False, "error": "Job not found"}))


        metadata = (await self.client.get(data_path, headers={"Cookie": owner_cookie})).json()
        self.assertEqual(metadata["notes"], "Réviser les angles")
        self.assertEqual(metadata["summary"], "**Saved summary**")
        self.assertEqual(metadata["ingestion"], {"job_id": job.id, "status": "succeeded", "error_code": None,
                                                 "source_kind": "document"})
        status = (await self.client.get(status_path, headers={"Cookie": owner_cookie})).json()
        self.assertEqual(status["result"], {"ok": True, "name": "lecture.txt", "chunks": 1})

    async def test_native_session_writes_enforce_csrf_ownership_and_source_fencing(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            other = User(username="other", email="other@example.test", password="fixture-hash")
            db.add_all([owner, other])

        headers = self.credentials(owner)
        create_path = "/api/session/create"
        wrong_token = {**headers, "X-CSRF-Token": "wrong"}
        self.assertEqual((await self.client.post(create_path, headers=wrong_token, json={})).status_code, 403)
        cross_site = {**headers, "Sec-Fetch-Site": "cross-site"}
        self.assertEqual((await self.client.post(create_path, headers=cross_site, json={})).status_code, 403)
        bad_payload = await self.client.post(create_path, headers=headers, json={"content_type": "unknown"})
        self.assertEqual((bad_payload.status_code, bad_payload.json()["error"]), (400, "Invalid request fields: content_type"))

        async def oversized():
            yield b"{}"
            yield b" " * 511

        too_large = await self.client.post(create_path, headers={**headers, "Content-Type": "application/json"},
                                           content=oversized())
        self.assertEqual(too_large.status_code, 413)


        created = await self.client.post(create_path, headers=headers, json={"content_type": "pdf"})
        self.assertEqual(created.status_code, 200)
        sid = created.json()["sid"]
        path = f"/api/session/{sid}"
        other_headers = self.credentials(other)
        self.assertEqual((await self.client.post(f"{path}/save_notes", headers=other_headers, json={})).status_code, 404)
        self.assertEqual((await self.client.post(f"{path}/clear_docs", headers=other_headers)).status_code, 404)
        self.assertEqual((await self.client.delete(f"{path}/delete", headers=other_headers)).status_code, 404)
        saved = await self.client.post(f"{path}/save_notes", headers=headers, json={"notes": "Keep my notes"})
        self.assertEqual((saved.status_code, saved.json()), (200, {"ok": True}))

        uploads = Path(self.config["UPLOAD_FOLDER"])
        owned_file = uploads / f"{sid}_lesson.pdf"
        owned_file.write_bytes(b"fixture file")
        shared_file = uploads / "shared-index.npz"
        shared_file.write_bytes(b"fixture index")
        with self.database.transaction() as db:
            study = db.query(StudySession).filter_by(sid=sid).one()
            study.pdf_filename = owned_file.name
            study.raw_text = "Saved source"
            study.summary = "Generated summary"
            db.add(Interaction(study_session=study, question="Saved chat"))
            jobs.enqueue(db, study, "fixture-job", "lecture.txt", "a" * 64, 12)
        lease = jobs.claim(self.database, "fixture-job")
        self.assertIsNotNone(lease)

        cleared = await self.client.post(f"{path}/clear_docs", headers=headers)
        self.assertEqual((cleared.status_code, cleared.json()), (200, {"ok": True}))
        self.assertFalse(jobs.complete(self.database, lease, lambda _: self.fail("Stale worker published"), "{}"))
        self.assertFalse(owned_file.exists())
        self.assertTrue(shared_file.exists())
        loaded = (await self.client.get(f"{path}/data", headers=headers)).json()
        self.assertEqual((loaded["notes"], loaded["summary"], loaded["content_type"]), ("Keep my notes", "", "topic"))
        with self.database.session() as db:
            self.assertEqual(db.query(Interaction).one().question, "Saved chat")

        deleted = await self.client.delete(f"{path}/delete", headers=headers)
        self.assertEqual((deleted.status_code, deleted.json()), (200, {"ok": True}))
        self.assertEqual((await self.client.get(f"{path}/data", headers=headers)).status_code, 404)
        self.assertEqual((await self.client.get(f"{path}/ingestion/fixture-job", headers=headers)).status_code, 404)

    async def test_native_document_upload_and_annotations(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            other = User(username="other", email="other@example.test", password="fixture-hash")
            study = StudySession(user=owner, topic="Notes test", content_type="text")
            db.add_all([study, other])

        path = f"/api/session/{study.sid}"
        headers = self.credentials(owner)
        other_headers = self.credentials(other)
        file = {"file": ("lecture.txt", b"Synthetic document", "text/plain")}


        untrusted = await self.client.post(f"{path}/upload_doc", headers={**headers, "X-CSRF-Token": ""}, files=file)
        self.assertEqual(untrusted.status_code, 403)

        async def unread_upload():
            self.fail("A cross-account upload body was parsed")
            yield b""

        foreign = await self.client.post(f"{path}/upload_doc", headers={
            **other_headers, "Content-Type": "multipart/form-data; boundary=fixture",
        }, content=unread_upload())
        self.assertEqual(foreign.status_code, 404)
        oversized = await self.client.post(f"{path}/upload_doc", headers=headers,
                                           files={"file": ("large.txt", b"x" * 512)})
        self.assertEqual(oversized.status_code, 413)
        multiple = await self.client.post(f"{path}/upload_doc", headers=headers,
                                           files=[("file", ("first.txt", b"first")), ("file", ("second.txt", b"second"))])
        self.assertEqual(multiple.status_code, 400)
        invalid = await self.client.post(f"{path}/upload_doc", headers=headers,
                                         files={"file": ("invalid.pdf", b"fixture text")})
        self.assertEqual(invalid.status_code, 415)
        with self.database.session() as db:
            self.assertEqual(db.query(IngestionJob).count(), 0)

        submitted = await self.client.post(f"{path}/upload_doc", headers=headers, files=file)
        self.assertEqual(submitted.status_code, 202)
        job_id = submitted.json()["job_id"]
        self.assertEqual(submitted.headers["Location"], f"{path}/ingestion/{job_id}")
        self.assertEqual(submitted.headers["Preference-Applied"], "respond-async")
        self.assertTrue(process_once(self.database, self.config["UPLOAD_FOLDER"], job_id))
        status = (await self.client.get(submitted.headers["Location"], headers=headers)).json()
        self.assertEqual((status["status"], status["result"]["type"]), ("succeeded", "txt"))

        annotation = {"page": 1, "id": 7, "text": "Synthetic document", "color": "yellow", "rects": []}
        rejected = await self.client.post(f"{path}/annotations", headers=other_headers, json={"annotations": []})
        self.assertEqual(rejected.status_code, 404)
        malformed = await self.client.post(f"{path}/annotations", headers=headers, json={"annotations": "invalid"})
        self.assertEqual(malformed.status_code, 400)
        saved = await self.client.post(f"{path}/annotations", headers=headers, json={"annotations": [annotation]})
        self.assertEqual(saved.status_code, 200)
        result = await self.client.get(f"{path}/annotations", headers=headers)
        self.assertEqual(result.json(), {"ok": True, "annotations": [annotation]})

    async def test_native_chat_protects_and_persists_generated_messages(self):
        with self.database.transaction() as db:
            owner = User(username="owner", email="owner@example.test", password="fixture-hash")
            other = User(username="other", email="other@example.test", password="fixture-hash")
            study = StudySession(user=owner, topic="Equations", content_type="chat")
            db.add_all([study, other])

        path = f"/api/session/{study.sid}/thread/fixture-thread"
        headers = self.credentials(owner)
        reply = "## Inverse operations\n\n- Use **subtraction**."
        body = {"message": "How do I isolate x?", "history": [{"role": "user", "content": "Prior question"}]}


        with (
            patch.object(StudyAssistantHandler, "get_tutoring") as generate,
            patch.object(StudyAssistantHandler, "summarize_content") as summarize,
        ):
            no_csrf = await self.client.post(f"{path}/chat", json=body, headers={"Cookie": headers["Cookie"]})
            self.assertEqual(no_csrf.status_code, 403)
            foreign = await self.client.post(f"{path}/chat", json=body, headers=self.credentials(other))
            self.assertEqual(foreign.status_code, 404)
            malformed = await self.client.post(f"{path}/chat", json={"message": []}, headers=headers)
            self.assertEqual(malformed.status_code, 400)
            generate.assert_not_called()

            generate.side_effect = RuntimeError("private provider diagnostics")
            failed = await self.client.post(f"{path}/chat", json=body, headers=headers)
            self.assertEqual((failed.status_code, failed.json()), (502, {
                "ok": False, "error": "Tutor request failed. Please retry.",
            }))
            summarize.side_effect = RuntimeError("private provider diagnostics")
            failed_summary = await self.client.post(f"/api/session/{study.sid}/summarize", headers=headers)
            self.assertEqual((failed_summary.status_code, failed_summary.json()), (500, {
                "ok": False, "error": "Study request failed. Please retry.",
            }))
            with self.database.session() as db:
                self.assertEqual(db.query(Interaction).count(), 0)
                self.assertEqual(db.get(StudySession, study.id).summary, "")

            generate.side_effect = None
            generate.return_value = reply
            sent = await self.client.post(f"{path}/chat", json=body, headers=headers)
            self.assertEqual(sent.status_code, 200)
            generate.assert_called_with(student_question=body["message"], context="Student: Prior question")
            self.assertEqual(sent.json()["thread_name"], body["message"])
            self.assertIn("<strong>subtraction</strong>", sent.json()["result_html"])

            history = await self.client.get(f"{path}/messages", headers=headers)
            self.assertEqual(history.json(), {"ok": True, "messages": [
                {"role": "user", "content": body["message"]},
                {"role": "assistant", "kind": "chat", "content": reply, "content_html": sent.json()["result_html"]},
            ]})
