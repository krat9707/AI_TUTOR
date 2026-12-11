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
from axiom.models import IngestionJob, StudySession, User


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
