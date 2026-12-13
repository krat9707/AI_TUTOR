"""Rehearse provider throttling without contacting an inference endpoint."""

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import requests
from openai import RateLimitError

from axiom import create_app
from axiom.ai import cloudflare, cooldowns, voyage
from axiom.ai.agents import StudyAgents
from axiom.ai.assistant import StudyAssistantHandler
from axiom.ai.embeddings import CLOUDFLARE_MODEL, DIMENSIONS, EMBED_MODEL, embed_chunks, embed_query, embedding_models
from axiom.ai.provider_status import provider_status
from axiom.ai.reranking import voyage_rerank_model
from axiom.ai.retrieval import RAGHelper
from axiom.database import Database
from axiom.models import StudySession, User
from axiom.worker import process_once
from http_fixture import client_for, make_app


def reply(status, data, headers=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(data).encode()
    response.headers.update(headers or {})
    return response


class ProviderCooldownTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.env = {"CLOUDFLARE_ACCOUNT_ID": "fixture-account", "CLOUDFLARE_API_TOKEN": "fixture-workers",
                    "VOYAGE_API_KEY": "fixture-voyage", "VOYAGE_EMBED_MODEL": "", "VOYAGE_RERANK_MODEL": ""}
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch("axiom.ai.cloudflare._exhausted_days", {}))
        self.enterContext(patch("axiom.ai.voyage._rate_limited_until", {}))
        self.app = make_app(self, {"TESTING": True, "SECRET_KEY": "provider-fixture",
                                  "DATABASE_URL": f"sqlite:///{root / 'fixture.db'}",
                                  "UPLOAD_FOLDER": str(root / "uploads"), "AVATAR_FOLDER": str(root / "avatars")})
        self.client = client_for(self, self.app)
        self.db = self.app.state.database
        self.worker = Database(self.db.engine.url)
        self.addCleanup(self.worker.close)
        self.vector = [1.0] + [0.0] * (DIMENSIONS - 1)

    def fixture_session(self):
        with self.db.transaction() as db:
            learner = User(username="fixture", email="fixture@example.test", password="fixture-only")
            study = StudySession(user=learner, topic="Fixture lecture", content_type="text")
            db.add(study)
            db.flush()
            cookie = self.app.state.cookies.serializer.dumps({"user_id": learner.id, "csrf_token": "fixture"})
            return f"/api/session/{study.sid}", {"Cookie": f"session={cookie}", "X-CSRF-Token": "fixture"}

    def test_web_quota_observation_reaches_worker_embedding_threads(self):
        path, headers = self.fixture_session()
        queued = self.client.post(f"{path}/upload_doc", files={"file": ("fixture.txt", b"A syntax lesson")},
                                  headers={**headers, "Prefer": "respond-async"})
        self.assertEqual(queued.status_code, 202)

        def provider(_handler, _question, _context):
            self.assertIsNone(embed_chunks(["A syntax lesson"], "fixture-workers", CLOUDFLARE_MODEL))
            return "Fixture answer"

        with (patch.object(StudyAssistantHandler, "get_tutoring", provider),
              patch("requests.post", return_value=reply(429, {"errors": [{"code": 3036}]})) as request):
            answer = self.client.post(f"{path}/tutor", json={"question": "What is syntax?"}, headers=headers)
        self.assertEqual(answer.status_code, 200, answer.text)
        request.assert_called_once()
        self.assertGreater(cooldowns.retry_after(self.worker, cloudflare.account_cooldown_key()), 0)

        with (patch("axiom.ai.cloudflare._exhausted_days", {}),
              patch("requests.post", return_value=reply(200, {"data": [{"index": 0, "embedding": self.vector}]})) as request):
            job = queued.json()["job_id"]
            self.assertTrue(process_once(self.worker, self.app.state.config["UPLOAD_FOLDER"], job))
            self.assertEqual([call.args[0] for call in request.call_args_list], [voyage.EMBED_URL])
        self.assertEqual(self.client.get(f"{path}/ingestion/{job}", headers=headers).json()["status"], "succeeded")

    def test_voyage_cooldown_and_cli_are_scoped_to_endpoint_credential_and_model(self):
        key = self.env["VOYAGE_API_KEY"]
        with (cooldowns.use_provider_cooldowns(self.db),
              patch("requests.post", return_value=reply(429, {}, {"Retry-After": "120"}))):
            self.assertIsNone(voyage.post(voyage.EMBED_URL, key, {"model": EMBED_MODEL}, timeout=8))
        with (patch("axiom.ai.voyage._rate_limited_until", {}), cooldowns.use_provider_cooldowns(self.worker),
              patch("requests.post", return_value=reply(200, {"data": [{"index": 1}]})) as request):
            self.assertNotIn(EMBED_MODEL, embedding_models())
            self.assertIn(EMBED_MODEL, embedding_models(include_rate_limited=True))
            self.assertIsNone(voyage.post(voyage.EMBED_URL, key, {"model": EMBED_MODEL}, timeout=8))
            request.assert_not_called()
            self.assertIsNotNone(voyage.post(voyage.RERANK_URL, key, {"model": EMBED_MODEL}, timeout=8))
            self.assertIsNotNone(voyage.post(voyage.EMBED_URL, key, {"model": "voyage-4"}, timeout=8))
            self.assertIsNotNone(voyage.post(voyage.EMBED_URL, "rotated-fixture", {"model": EMBED_MODEL}, timeout=8))
        env = {"PATH": os.environ["PATH"], "PYTHON_DOTENV_DISABLED": "1", "DATABASE_URL": str(self.db.engine.url), **self.env}
        result = subprocess.run([sys.executable, "-m", "axiom.worker", "--provider-status"], env=env,
                                capture_output=True, text=True, check=True, timeout=10)
        status = json.loads(result.stdout)
        self.assertGreater(status["voyage"]["embeddings"]["retry_after_seconds"], 0)
        self.assertEqual(status["voyage"]["reranking"]["retry_after_seconds"], 0)
        self.assertNotIn(key, result.stdout)
        self.assertNotIn(self.env["CLOUDFLARE_ACCOUNT_ID"], result.stdout)
        self.assertNotIn(self.env["CLOUDFLARE_API_TOKEN"], result.stdout)

    def test_transient_cloudflare_error_allows_next_call(self):
        with (cooldowns.use_provider_cooldowns(self.db), patch("requests.post", side_effect=[
            reply(429, {"errors": [{"code": 3040}]}), reply(200, {"data": [{"index": 0, "embedding": self.vector}]}),
        ]) as request):
            self.assertIsNone(embed_query("Capacity fixture", "fixture-workers", CLOUDFLARE_MODEL))
            self.assertFalse(cloudflare.daily_limit_reached())
            self.assertIsNotNone(embed_query("Recovery fixture", "fixture-workers", CLOUDFLARE_MODEL))
        self.assertEqual(request.call_count, 2)
        self.assertEqual(provider_status(self.worker)["cloudflare_workers_ai"]["retry_after_seconds"], 0)

    def test_bm25_still_returns_evidence_when_all_provider_scopes_are_cooling_down(self):
        key = self.env["VOYAGE_API_KEY"]
        with cooldowns.use_provider_cooldowns(self.db):
            cooldowns.record(cloudflare.account_cooldown_key(), wait_ms=120_000)
            cooldowns.record(voyage.cooldown_key(voyage.EMBED_URL, key, EMBED_MODEL), wait_ms=120_000)
            cooldowns.record(voyage.cooldown_key(voyage.RERANK_URL, key, voyage_rerank_model()), wait_ms=120_000)
        evidence = "Enzyme activity depends on temperature."
        with cooldowns.use_provider_cooldowns(self.worker), patch("requests.post") as request:
            index = RAGHelper()
            index._ingest(["Introduction to plane geometry.", evidence])
            self.assertEqual(index.query("enzyme activity", k=1), [evidence])
        request.assert_not_called()

    def test_selected_cloudflare_chat_observes_quota_for_retrieval(self):
        response = httpx.Response(429, request=httpx.Request("POST", "https://api.cloudflare.com/"),
                                  json={"error": {"code": "3036"}})
        failure = RateLimitError("Fixture quota", response=response, body=response.json())
        agents = StudyAgents("Fixture", "beginner", "", provider="cloudflare")
        with (cooldowns.use_provider_cooldowns(self.db), patch("openai.OpenAI") as sdk):
            sdk.return_value.chat.completions.create.side_effect = failure
            with self.assertRaises(RateLimitError):
                agents._direct_chat("System fixture", "User fixture")
            with self.assertRaisesRegex(ValueError, "daily quota"):
                agents._direct_chat("System fixture", "User fixture")
            sdk.assert_called_once()
        with patch("axiom.ai.cloudflare._exhausted_days", {}), cooldowns.use_provider_cooldowns(self.worker):
            self.assertEqual(list(embedding_models()), [EMBED_MODEL])

    def test_voyage_retry_after_dates_and_invalid_headers(self):
        with patch("axiom.ai.voyage.datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 13, 0, 0, 0, tzinfo=timezone.utc)
            self.assertEqual(voyage._retry_after("Sun, 13 Dec 2026 00:00:30 GMT"), 30)
            self.assertEqual(voyage._retry_after("invalid"), 60)
