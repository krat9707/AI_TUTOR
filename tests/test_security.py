"""HTTP boundary regression tests, isolated from real credentials and data."""
import os
import re
import unittest
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from axiom import create_app
from axiom.models import AuthSession, OAuthAttempt, User, utc_now
from axiom.services.auth_sessions import prune_expired, token_digest
from http_fixture import client_for, make_app


class SecurityTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"GROQ_API_KEY": "fixture", "GOOGLE_CLIENT_ID": "", "GOOGLE_CLIENT_SECRET": "", "GOOGLE_REDIRECT_URI": ""}))
        self.config = {"TESTING": True, "SECRET_KEY": "isolated-test-key", "DATABASE_URL": f"sqlite:///{directory / 'fixture.db'}", "UPLOAD_FOLDER": str(directory / "uploads")}
        self.app = make_app(self, self.config)
        self.client = client_for(self, self.app)

    def headers(self, page="/register", *, client=None):
        response = (client or self.client).get(page)
        token = re.search(r'<meta name="csrf-token" content="([^\"]+)"', response.text).group(1)
        return {"X-CSRF-Token": token}

    def register(self):
        return self.client.post("/api/auth/register", headers=self.headers(), json={"username": "fixture", "email": "fixture@example.test", "password": "fixture-password"})

    def sign_in(self, client, password="fixture-password"):
        return client.post("/api/auth/login", headers=self.headers("/login", client=client),
                           json={"identifier": "fixture", "password": password})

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
        self.assertIn("SameSite=lax", cookie)
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.client.post("/api/auth/logout", headers=headers).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/logout", headers=self.headers("/dashboard")).status_code, 200)

    def test_invalid_input_is_structured_and_does_not_expose_values(self):
        secret_fixture = "fixture-sensitive-value-" * 100
        response = self.client.post("/api/auth/register", headers=self.headers(),
                                    json={"username": ["invalid"], "email": "fixture@example.test", "password": secret_fixture})
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.json()["error"])
        self.assertNotIn(secret_fixture, response.text)
        self.assertEqual(self.register().status_code, 200)
        headers = self.headers("/dashboard")
        response = self.client.post("/api/session/create", headers=headers, json={"content_type": "unsupported"})
        self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/session/create", headers=headers, json={"topic": {"unexpected": True}})
        self.assertEqual(response.status_code, 400)

    def test_deleted_user_session_is_not_authenticated(self):
        self.assertEqual(self.register().status_code, 200)
        with self.app.state.database.transaction() as db:
            db.delete(db.query(User).one())
        self.assertEqual(self.client.get("/api/user/stats").status_code, 401)
        self.assertIsNone(self.client.cookies.get("session"))

    def test_logout_revokes_a_copied_cookie_across_replicas(self):
        self.assertEqual(self.register().status_code, 200)
        replica = make_app(self, self.config)
        second = client_for(self, replica)
        self.assertEqual(self.sign_in(second).status_code, 200)
        independent = {"Cookie": f"session={second.cookies['session']}"}
        csrf = self.headers("/dashboard")
        copied = {"Cookie": f"session={self.client.cookies['session']}"}
        self.assertEqual(second.get("/api/user/stats", headers=copied).status_code, 200)
        self.assertEqual(self.client.post("/api/auth/logout", headers=csrf).status_code, 200)
        self.assertEqual(second.get("/api/user/stats", headers=copied).status_code, 401)
        self.assertEqual(second.get("/api/user/stats", headers=independent).status_code, 200)

    def test_password_change_replaces_this_login_and_revokes_other_logins(self):
        self.assertEqual(self.register().status_code, 200)
        other = client_for(self, make_app(self, self.config))
        self.assertEqual(self.sign_in(other).status_code, 200)
        headers = self.headers("/profile")
        old_cookie = self.client.cookies["session"]
        login_state = self.app.state.cookies.open(old_cookie)
        with self.app.state.database.session() as db:
            row = db.query(AuthSession).filter_by(digest=token_digest(login_state["auth_token"])).one()
            self.assertNotEqual(row.digest, login_state["auth_token"])
        change = self.client.post("/api/auth/update_profile", headers=headers,
                                  json={"current_password": "fixture-password", "new_password": "fixture-updated"})
        self.assertEqual(change.status_code, 200)
        self.assertNotEqual(self.client.cookies["session"], old_cookie)
        self.assertEqual(self.client.get("/api/user/stats").status_code, 200)
        self.assertEqual(other.get("/api/user/stats").status_code, 401)
        self.assertEqual(other.get("/api/user/stats", headers={"Cookie": f"session={old_cookie}"}).status_code, 401)
        self.assertEqual(self.client.post("/api/auth/update_profile", headers=headers,
                                          json={"full_name": "Still signed in"}).status_code, 200)
        self.assertEqual(self.sign_in(other).status_code, 401)
        self.assertEqual(self.sign_in(other, "fixture-updated").status_code, 200)

    def test_database_expiry_and_pruning(self):
        self.assertEqual(self.register().status_code, 200)
        database = self.app.state.database
        past = utc_now() - timedelta(seconds=1)
        future = utc_now() + timedelta(hours=1)
        with database.transaction() as db:
            db.query(AuthSession).one().expires_at = past
            db.add_all([OAuthAttempt(digest="a" * 64, verifier="expired", expires_at=past),
                        OAuthAttempt(digest="b" * 64, verifier="valid", expires_at=future)])
        self.assertEqual(self.client.get("/api/user/stats").status_code, 401)
        self.assertEqual(prune_expired(database, limit=1), 2)
        self.assertEqual(prune_expired(database, limit=1), 0)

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
        production = make_app(self, {**self.config, "AXIOM_ENV": "production", "SECRET_KEY": "x" * 64, "AXIOM_TRUSTED_HOSTS": ("axiom.example.test",)})
        c = client_for(self, production)
        self.assertEqual(c.get("/login").status_code, 400)
        response = c.get("https://axiom.example.test/login")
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
        self.app.state.config.update(GOOGLE_CLIENT_ID="fixture", GOOGLE_CLIENT_SECRET="fixture")
        self.client.get("/auth/google")
        state = self.app.state.cookies.open(self.client.cookies.get("session"))["oauth_state"]
        post.return_value = Mock(status_code=200, json=lambda: {"access_token": "fixture-token"})
        get.return_value = Mock(status_code=200, json=lambda: {"sub": "fixture-google-id", "email": "fixture@example.test", "email_verified": True})
        self.assertEqual(self.client.get(f"/auth/google/callback?code=fixture&state={state}").status_code, 302)
        with self.app.state.database.transaction() as db:
            self.assertIsNone(db.query(User).one().google_id)
        self.assertEqual(self.client.get("/api/user/stats").status_code, 401)
        self.assertEqual(self.client.get(f"/auth/google/callback?code=fixture&state={state}").status_code, 302)
        self.assertEqual(post.call_count, 1)

    def test_google_attempt_is_bound_to_cookie_expiry_and_single_use(self):
        self.app.state.config.update(GOOGLE_CLIENT_ID="fixture", GOOGLE_CLIENT_SECRET="fixture")
        start = self.client.get("/auth/google")
        state = parse_qs(urlsplit(start.headers["Location"]).query)["state"][0]
        original = self.client.cookies["session"]
        self.assertNotIn("oauth_verifier", self.app.state.cookies.open(original))
        auth_headers = {"Cookie": f"session={original}"}
        replica = make_app(self, {**self.config, "GOOGLE_CLIENT_ID": "fixture", "GOOGLE_CLIENT_SECRET": "fixture"})
        other = client_for(self, replica)
        callback = "/auth/google/callback"
        params = {"code": "fixture", "state": state}
        identity = ("new-google", "new@example.test", "Fixture")
        with patch("axiom.services.google_login.fetch_identity", return_value=identity) as exchange:
            self.assertEqual(other.get(callback, params=params).headers["Location"], "/login")
            exchange.assert_not_called()
            self.assertEqual(other.get(callback, params=params, headers=auth_headers).headers["Location"], "/dashboard")
            self.assertEqual(self.client.get(callback, params=params, headers=auth_headers).headers["Location"], "/login")
            exchange.assert_called_once()

            self.client.cookies.clear()
            restart = self.client.get("/auth/google")
            new_state = parse_qs(urlsplit(restart.headers["Location"]).query)["state"][0]
            with self.app.state.database.transaction() as db:
                db.get(OAuthAttempt, token_digest(new_state)).expires_at = utc_now() - timedelta(seconds=1)
            self.assertEqual(self.client.get(callback, params={**params, "state": new_state}).headers["Location"], "/login")
            exchange.assert_called_once()
