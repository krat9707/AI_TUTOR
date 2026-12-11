"""Native ASGI probes and Flask HTTP compatibility."""

import json
import re
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from sqlalchemy import text

from axiom import create_app
from axiom.ai.assistant import StudyAssistantHandler
from axiom.models import IngestionJob, Interaction, StudySession, User
from axiom.services import jobs
from axiom.worker import process_once


@unittest.skipUnless(find_spec("fastapi") and find_spec("a2wsgi"), "ASGI extra is optional")
class ASGITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from axiom.asgi import asgi_from_flask

        directory = Path(self.enterContext(TemporaryDirectory()))
        self.config = {
            "TESTING": True, "AXIOM_ENV": "production", "SECRET_KEY": "fixture-only-" * 3,
            "AXIOM_TRUSTED_HOSTS": ("axiom.example.test",), "MAX_CONTENT_LENGTH": 512,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{directory / 'fixture.db'}",
            "UPLOAD_FOLDER": str(directory / "uploads"),
        }
        flask_app = create_app(self.config)
        self.flask_app = flask_app
        self.flask = flask_app.test_client()
        self.database = flask_app.extensions["axiom_database"]
        app = asgi_from_flask(flask_app)
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.base_url = "https://axiom.example.test"
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=self.base_url,
        ))

    def credentials(self, account):
        serializer = self.flask_app.session_interface.get_signing_serializer(self.flask_app)
        token = "fixture-csrf-token"
        signed = serializer.dumps({"user_id": account.id, "csrf_token": token})
        return {"Cookie": f"session={signed}", "X-CSRF-Token": token}

    async def test_health_checks_match_flask_and_reject_untrusted_hosts(self):
        headers = ("cache-control", "x-content-type-options", "x-frame-options",
                   "referrer-policy", "strict-transport-security")
        for path in ("/health/live", "/health/ready"):
            for host in ("axiom.example.test:443", "untrusted.example.test", ""):
                expected = self.flask.get(path, base_url=self.base_url, headers={"Host": host})
                actual = await self.client.get(path, headers={"Host": host})
                self.assertEqual((actual.status_code, actual.json()), (expected.status_code, expected.json))
                for name in headers:
                    self.assertEqual(actual.headers[name], expected.headers[name])
            head = await self.client.head(path)
            self.assertEqual((head.status_code, head.content), (200, b""))
            options = await self.client.options(path)
            self.assertEqual(set(options.headers["allow"].split(", ")), {"GET", "HEAD", "OPTIONS"})

        with self.database.engine.begin() as connection:
            connection.execute(text("UPDATE axiom_schema_version SET version = 0"))
        response = await self.client.get("/health/ready")
        self.assertEqual((response.status_code, response.json()), (503, {"status": "unavailable"}))
        self.assertEqual((await self.client.get("/health/live")).status_code, 200)

    async def test_bridge_preserves_csrf_cookies_and_streamed_body_limits(self):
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
        for attribute in ("Secure", "HttpOnly", "SameSite=Lax"):
            self.assertIn(attribute, accepted.headers["set-cookie"])
        self.assertIn("Study History", (await self.client.get("/history")).text)

    async def test_factory_requires_explicit_migration(self):
        from axiom.asgi import create_asgi_app

        path = self.database.engine.url.database + ".unmigrated"
        with self.assertRaisesRegex(RuntimeError, "explicit migration"):
            create_asgi_app({**self.config, "TESTING": False, "AXIOM_ENV": "development",
                             "SQLALCHEMY_DATABASE_URI": f"sqlite:///{path}"})
        self.assertFalse(Path(path).exists())

    async def test_native_session_reads_match_flask_for_saved_data_and_access(self):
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

        flask = self.flask_app.test_client(use_cookies=False)
        serializer = self.flask_app.session_interface.get_signing_serializer(self.flask_app)

        def cookie(user_id):
            return "session=" + serializer.dumps({"user_id": user_id, "_permanent": True})

        owner_cookie = cookie(owner.id)
        with patch("itsdangerous.timed.time.time", return_value=1):
            expired = cookie(owner.id)
        data_path = f"/api/session/{study.sid}/data"
        status_path = f"/api/session/{study.sid}/ingestion/{job.id}"
        wrong_session_path = f"/api/session/{other_study.sid}/ingestion/{job.id}"
        tracked_headers = ("vary", "set-cookie", "content-type", "cache-control", "strict-transport-security")

        for path in (data_path, status_path):
            for signed_cookie, expected_code in ((owner_cookie, 200), (cookie(reader.id), 404),
                                                 ("", 401), ("session=invalid", 401),
                                                 (expired, 401), (cookie(999999), 401)):
                with self.subTest(path=path, code=expected_code):
                    headers = {"Cookie": signed_cookie}
                    expected = flask.get(path, headers=headers, base_url=self.base_url)
                    actual = await self.client.get(path, headers=headers)
                    self.assertEqual(actual.status_code, expected_code)
                    self.assertEqual((actual.status_code, actual.content), (expected.status_code, expected.data))
                    for name in tracked_headers:
                        self.assertEqual(actual.headers.get(name), expected.headers.get(name))

            allowed = await self.client.head(path, headers={"Cookie": owner_cookie})
            self.assertEqual((allowed.status_code, allowed.content), (200, b""))
            wrong_host = await self.client.get(path, headers={"Cookie": owner_cookie, "Host": "untrusted.example.test"})
            self.assertEqual((wrong_host.status_code, wrong_host.json()), (400, {"error": "Untrusted host"}))

        missing_job = await self.client.get(wrong_session_path, headers={"Cookie": owner_cookie})
        self.assertEqual((missing_job.status_code, missing_job.json()), (404, {"ok": False, "error": "Job not found"}))

        def unexpected_flask_read(*args, **kwargs):
            self.fail("ASGI session read reached a Flask view")

        with patch.dict(self.flask_app.view_functions, {
            "api_session_data": unexpected_flask_read, "api_ingestion_status": unexpected_flask_read,
        }):
            metadata = (await self.client.get(data_path, headers={"Cookie": owner_cookie})).json()
            self.assertEqual(metadata["notes"], "Réviser les angles")
            self.assertEqual(metadata["summary"], "**Saved summary**")
            self.assertEqual(metadata["ingestion"], {"job_id": job.id, "status": "succeeded", "error_code": None})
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

        def unexpected_flask_write(*args, **kwargs):
            self.fail("ASGI write reached a Flask view")

        with patch.dict(self.flask_app.view_functions, dict.fromkeys(
            ("api_create_session", "api_save_user_notes", "api_clear_docs", "api_delete_session"), unexpected_flask_write,
        )):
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

        def unexpected_flask_document_route(*args, **kwargs):
            self.fail("ASGI document request reached a Flask view")

        with patch.dict(self.flask_app.view_functions, dict.fromkeys(
            ("api_upload_doc", "api_get_annotations", "api_save_annotations"), unexpected_flask_document_route,
        )):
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

        def unexpected_flask_route(**kwargs):
            self.fail("ASGI tutor request reached a Flask view")

        with (
            patch.dict(self.flask_app.view_functions, dict.fromkeys(
                ("api_chat_message", "api_thread_messages", "api_summarize"), unexpected_flask_route,
            )),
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
