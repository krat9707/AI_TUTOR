"""HTTP boundary regression tests, isolated from real credentials and data."""
import os
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from axiom import create_app
from axiom.models import User
from axiom.web_db import db


class SecurityTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"GROQ_API_KEY": "fixture", "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "GOOGLE_REDIRECT_URI": ""}))
        self.config = {"TESTING": True, "SECRET_KEY": "isolated-test-key", "SQLALCHEMY_DATABASE_URI": f"sqlite:///{directory / 'fixture.db'}", "UPLOAD_FOLDER": str(directory / "uploads")}
        self.app = create_app(self.config)
        self.client = self.app.test_client()

    def headers(self, page="/register"):
        response = self.client.get(page)
        token = re.search(r'<meta name="csrf-token" content="([^\"]+)"', response.get_data(as_text=True)).group(1)
        return {"X-CSRF-Token": token}

    def register(self):
        return self.client.post("/api/auth/register", headers=self.headers(), json={"username": "fixture", "email": "fixture@example.test", "password": "fixture-password"})

    def test_csrf_and_cookie_headers(self):
        data = {"username": "fixture", "email": "fixture@example.test", "password": "fixture-password"}
        self.assertEqual(self.client.post("/api/auth/register", json=data).status_code, 403)
        headers = self.headers()
        self.assertEqual(self.client.post("/api/auth/register", json=data, headers={"X-CSRF-Token": "forged"}).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/register", json=data, headers={**headers, "Sec-Fetch-Site": "cross-site"}).status_code, 403)
        response = self.client.post("/api/auth/register", json=data, headers=headers)
        self.assertEqual(response.status_code, 200)
        cookie = response.headers.get("Set-Cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/logout", headers=self.headers("/dashboard")).status_code, 200)

    def test_invalid_input_is_structured_and_does_not_expose_values(self):
        secret_fixture = "fixture-sensitive-value-" * 100
        response = self.client.post("/api/auth/register", headers=self.headers(),
                                    json={"username": ["invalid"], "email": "fixture@example.test", "password": secret_fixture})
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.json["error"])
        self.assertNotIn(secret_fixture, response.get_data(as_text=True))
        self.assertEqual(self.register().status_code, 200)
        headers = self.headers("/dashboard")
        response = self.client.post("/api/session/create", headers=headers, json={"content_type": "unsupported"})
        self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/session/create", headers=headers, json={"topic": {"unexpected": True}})
        self.assertEqual(response.status_code, 400)

    def test_deleted_user_session_is_not_authenticated(self):
        self.assertEqual(self.register().status_code, 200)
        with self.app.app_context():
            db.session.delete(db.session.query(User).one())
            db.session.commit()
        self.assertEqual(self.client.get("/api/user/stats").status_code, 401)
        with self.client.session_transaction() as session:
            self.assertNotIn("user_id", session)

    def test_debug_removed_and_unknown_model_rejected(self):
        self.assertEqual(self.client.post("/api/debug", json={"msg": "fixture"}).status_code, 404)
        self.assertEqual(self.register().status_code, 200)
        response = self.client.post("/api/session/create", headers=self.headers("/dashboard"), json={"topic": "fixture", "provider": "groq", "model": "unknown-fixture"})
        self.assertEqual(response.status_code, 400)

    def test_production_config_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "stable SECRET_KEY"):
            create_app({**self.config, "AXIOM_ENV": "production", "SECRET_KEY": "short"})
        with self.assertRaisesRegex(RuntimeError, "AXIOM_TRUSTED_HOSTS"):
            create_app({**self.config, "AXIOM_ENV": "production", "SECRET_KEY": "x" * 64, "AXIOM_TRUSTED_HOSTS": ()})
        production = create_app({**self.config, "AXIOM_ENV": "production", "SECRET_KEY": "x" * 64, "AXIOM_TRUSTED_HOSTS": ("axiom.example.test",)})
        c = production.test_client()
        self.assertEqual(c.get("/login").status_code, 400)
        response = c.get("/login", base_url="https://axiom.example.test")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Secure", response.headers["Set-Cookie"])
        self.assertIn("max-age", response.headers["Strict-Transport-Security"])

    @patch("requests.post")
    def test_oauth_missing_state_never_exchanges_code(self, post):
        self.assertEqual(self.client.get("/auth/google/callback?code=fixture").status_code, 302)
        post.assert_not_called()

    @patch("requests.get")
    @patch("requests.post")
    def test_oauth_email_is_not_implicit_account_link(self, post, get):
        self.assertEqual(self.register().status_code, 200)
        self.client.post("/api/auth/logout", headers=self.headers("/dashboard"))
        self.app.config.update(GOOGLE_CLIENT_ID="fixture", GOOGLE_CLIENT_SECRET="fixture")
        self.client.get("/auth/google")
        with self.client.session_transaction() as session:
            state = session["oauth_state"]
        post.return_value = Mock(status_code=200, json=lambda: {"access_token": "fixture-token"})
        get.return_value = Mock(status_code=200, json=lambda: {"sub": "fixture-google-id", "email": "fixture@example.test", "email_verified": True})
        self.assertEqual(self.client.get(f"/auth/google/callback?code=fixture&state={state}").status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.query(User).one().google_id)
        self.assertEqual(self.client.get("/api/user/stats").status_code, 401)
        self.assertEqual(self.client.get(f"/auth/google/callback?code=fixture&state={state}").status_code, 302)
        self.assertEqual(post.call_count, 1)
