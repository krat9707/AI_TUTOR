"""Verify shared admission budgets with synthetic accounts and a disposable SQLite database."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
from sqlalchemy import func, literal, select
from werkzeug.security import generate_password_hash

from axiom import create_app
from axiom.models import IngestionJob, StudySession, User
from axiom.rate_limits import RateLimited, RequestRateLimits, _budgets, client_network, prune_expired
from http_fixture import session_cookie


class RequestBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = Path(self.enterContext(TemporaryDirectory()))
        app = self.app = create_app({
            "TESTING": True, "SECRET_KEY": "fixture-only", "DATABASE_URL": f"sqlite:///{path / 'test.db'}",
            "UPLOAD_FOLDER": str(path / "uploads"), "AVATAR_FOLDER": str(path / "avatars"), "AXIOM_S3_BUCKET": "",
            "AXIOM_LOGIN_NETWORK_BURST": 3, "AXIOM_LOGIN_ACCOUNT_BURST": 2, "AXIOM_SIGNUP_NETWORK_BURST": 1,
            "AXIOM_OAUTH_NETWORK_BURST": 1, "AXIOM_SOURCE_REQUEST_BURST": 1, "AXIOM_PASSWORD_BURST": 1,
            "GOOGLE_CLIENT_ID": "fixture", "GOOGLE_CLIENT_SECRET": "fixture",
        })
        self.database = app.state.database
        await self.enterAsyncContext(app.router.lifespan_context(app))
        with self.database.transaction() as db:
            account = User(username="learner", email="learner@example.test", password=generate_password_hash("fixture-password"))
            study = StudySession(user=account, topic="Fixture", content_type="text")
            db.add(study)
            db.flush()
            self.user_id, self.sid = account.id, study.sid
        self.now_ms = 1_000_000
        self.enterContext(patch("axiom.rate_limits._clock_ms", side_effect=lambda _: literal(self.now_ms)))
        self.client = await self.client_from("192.0.2.10")

    async def client_from(self, address):
        return await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=(address, 1234)), base_url="http://axiom.example.test",
        ))

    def headers(self, user_id=None):
        cookie = (session_cookie(self.app, user_id, "fixture") if user_id is not None
                  else self.app.state.cookies.serializer.dumps({"csrf_token": "fixture"}))
        return {"Cookie": f"session={cookie}", "X-CSRF-Token": "fixture"}

    def check_throttle(self, response, seconds):
        self.assertEqual((response.status_code, response.json()["error_code"]), (429, "rate_limited"))
        self.assertEqual(response.headers["Retry-After"], str(seconds))
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")

    async def test_login_budget_shares_username_and_email_across_peers_and_expires(self):
        async def login(client, identifier, password):
            return await client.post("/api/auth/login", headers=self.headers(),
                                     json={"identifier": identifier, "password": password})

        other = await self.client_from("192.0.2.11")
        self.assertEqual((await login(self.client, "learner", "fixture-incorrect")).status_code, 401)
        self.assertEqual((await login(other, "LEARNER@example.test", "fixture-incorrect")).status_code, 401)
        self.check_throttle(await login(self.client, "learner", "fixture-password"), 30)
        self.now_ms += 30_000
        self.assertEqual((await login(self.client, "learner@example.test", "fixture-password")).status_code, 200)

    async def test_network_budget_covers_unknown_logins_and_signup_independently(self):
        for i in range(3):
            response = await self.client.post("/api/auth/login", headers=self.headers(),
                                              json={"identifier": f"fixture-unknown-{i}", "password": "fixture-incorrect"})
            self.assertEqual(response.status_code, 401)
        response = await self.client.post("/api/auth/login", headers=self.headers(),
                                          json={"identifier": "learner", "password": "fixture-password"})
        self.check_throttle(response, 20)

        async def signup(name):
            return await self.client.post("/api/auth/register", headers=self.headers(), json={
                "username": name, "email": f"{name}@example.test", "password": "fixture-password",
            })

        self.assertEqual((await signup("fixture-two")).status_code, 200)
        self.check_throttle(await signup("fixture-three"), 3600)

    async def test_source_budget_applies_across_modes_before_reading_next_upload_body(self):
        path = f"/api/session/{self.sid}"
        headers = self.headers(self.user_id)
        queued = await self.client.post(f"{path}/add_youtube", json={"url": "https://youtu.be/Rl0ludWTLxs"}, headers=headers)
        self.assertEqual(queued.status_code, 202)
        read = False

        async def body():
            nonlocal read
            read = True
            yield b"fixture"

        blocked = await self.client.post(f"{path}/upload_doc", content=body(),
                                         headers={**headers, "Content-Type": "multipart/form-data; boundary=fixture"})
        self.check_throttle(blocked, 60)
        self.assertFalse(read)
        self.assertEqual((await self.client.get(f"{path}/ingestion/{queued.json()['job_id']}", headers=headers)).status_code, 200)
        self.assertEqual((await self.client.post(f"{path}/save_notes", headers=headers, json={"notes": "Keep this"})).status_code, 200)
        with self.database.session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(IngestionJob)), 1)

    async def test_oauth_limits_redirects_and_provider_exchange_separately(self):
        other = await self.client_from("192.0.2.11")
        starts = [await client.get("/auth/google") for client in (self.client, other)]
        self.assertEqual([response.status_code for response in starts], [302, 302])
        self.check_throttle(await self.client.get("/auth/google"), 60)
        with patch("axiom.services.google_login.fetch_identity", return_value=None) as exchange:
            for client, response, expected in zip((self.client, other), starts, (302, 429), strict=True):
                state = parse_qs(urlsplit(response.headers["Location"]).query)["state"][0]
                response = await self.client.get("/auth/google/callback", params={"state": state, "code": "fixture"},
                                                 headers={"Cookie": f"session={client.cookies['session']}"})
                self.assertEqual(response.status_code, expected)
            exchange.assert_called_once()

    async def test_password_change_limit_preserves_profile_edits(self):
        path = "/api/auth/update_profile"
        headers = self.headers(self.user_id)
        wrong = await self.client.post(path, headers=headers,
                                       json={"current_password": "fixture-incorrect", "new_password": "fixture-new"})
        self.assertEqual(wrong.status_code, 401)
        edited = await self.client.post(path, headers=headers, json={"full_name": "Fixture Learner"})
        self.assertEqual(edited.status_code, 200)
        change = {"current_password": "fixture-password", "new_password": "fixture-new"}
        self.check_throttle(await self.client.post(path, headers=headers, json=change), 60)
        self.now_ms += 60_000
        self.assertEqual((await self.client.post(path, headers=headers, json=change)).status_code, 200)

    async def test_only_expired_hashed_buckets_are_pruned(self):
        limits = RequestRateLimits(self.app.state.config)
        with self.database.session() as db:
            limits.take(db, limits.source, "one")
            self.now_ms += 20_000
            limits.take(db, limits.source, "two")
            keys = db.scalars(select(_budgets.c.key)).all()
            self.assertEqual(len(keys), 2)
            for key in keys:
                self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.now_ms += 40_000
        self.assertEqual(prune_expired(self.database, limit=1), 1)
        with self.database.session() as db:
            with self.assertRaises(RateLimited) as blocked:
                limits.take(db, limits.source, "two")
            self.assertEqual(blocked.exception.retry_after, 20)
            limits.take(db, limits.source, "one")

    def test_peer_ipv6_subnet_and_ipv4_mapped_addresses(self):
        self.assertEqual(client_network("2001:db8:1234:5678::1"), client_network("2001:db8:1234:5678::2"))
        self.assertNotEqual(client_network("2001:db8:1234:5678::1"), client_network("2001:db8:1234:5679::1"))
        self.assertEqual(client_network("::ffff:192.0.2.10"), client_network("192.0.2.10"))
