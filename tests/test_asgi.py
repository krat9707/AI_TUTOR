"""Native ASGI probes and Flask HTTP compatibility."""

import json
import re
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from sqlalchemy import text

from axiom import create_app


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
