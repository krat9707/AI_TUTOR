import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import httpx
import requests

from axiom.ai import provider_events, voyage
from axiom.ai.agents import StudyAgents
from axiom.ai.reranking import rerank
from axiom.operations import provider_report, queue_alerts
from axiom.services.ingestion_admission import IngestionAdmission


class ProviderEventTests(unittest.TestCase):
    def test_queue_alert_uses_job_count_and_bytes(self):
        snapshot = {"oldest_ready_seconds": None, "expired_leases": 0, "queued_ready": 5,
                    "queued_delayed": 2, "running": 1, "active_input_bytes": 85}
        capacity = IngestionAdmission(max_jobs=10, max_account_jobs=4, max_bytes=100)
        self.assertEqual(queue_alerts(snapshot, 300, capacity), [])
        for pressure in ({"queued_ready": 6}, {"active_input_bytes": 90}):
            self.assertEqual([item["code"] for item in queue_alerts({**snapshot, **pressure}, 300, capacity)],
                             ["ingestion_queue_capacity"])

    def test_direct_generation_token_usage_and_timeout(self):
        study = StudyAgents("Fixture lesson", "beginner", "practice", provider="groq", model_name="test-model")
        usage = SimpleNamespace(prompt_tokens=17, completion_tokens=8, total_tokens=25)
        answer = SimpleNamespace(usage=usage, choices=[SimpleNamespace(message=SimpleNamespace(content="fixture answer"))])
        with (patch("axiom.ai.agents.get_api_key", return_value="fixture credential"),
              patch("openai.OpenAI") as client, self.assertLogs(provider_events.log, "INFO") as captured):
            client.return_value.chat.completions.create.side_effect = [answer, httpx.ReadTimeout("private error detail")]
            self.assertEqual(study._direct_chat("private instructions", "private question"), "fixture answer")
            with self.assertRaises(httpx.ReadTimeout):
                study._direct_chat("private instructions", "private question")

        first, second = [json.loads(row.getMessage()) for row in captured.records]
        self.assertEqual((first["provider"], first["operation"], first["outcome"], first["model"]),
                         ("groq", "generation", "ok", "test-model"))
        self.assertEqual(first["usage"], {"input_tokens": 17, "output_tokens": 8, "total_tokens": 25})
        self.assertGreaterEqual(first["latency_ms"], 0)
        self.assertEqual(second["outcome"], "timeout")
        self.assertNotIn("usage", second)
        for private in ("private", "fixture answer", "fixture credential"):
            self.assertNotIn(private, str(captured.output))

    def test_cooldown_skip_does_not_count_as_another_voyage_call(self):
        response = Mock(status_code=429, headers={"Retry-After": "10"})
        with (patch.dict(voyage._rate_limited_until, clear=True),
              patch("axiom.ai.voyage.cooldowns.shared_retry_after", return_value=0),
              patch("axiom.ai.voyage.cooldowns.record"),
              patch("axiom.ai.voyage.requests.post", return_value=response) as post,
              self.assertLogs(provider_events.log, "INFO") as captured):
            payload = {"model": "voyage-3", "input": ["fixture input"]}
            self.assertIsNone(voyage.post(voyage.EMBED_URL, "fixture credential", payload, timeout=1))
            self.assertIsNone(voyage.post(voyage.EMBED_URL, "fixture credential", payload, timeout=1))
        post.assert_called_once()
        self.assertEqual(len(captured.records), 1)
        row = json.loads(captured.records[0].getMessage())
        self.assertEqual((row["provider"], row["operation"], row["outcome"], row["http_status"]),
                         ("voyage", "embedding", "rate_limited", 429))

    def test_rerank_logs_calls_and_selected_fallback(self):
        response = Mock(status_code=200)
        response.json.return_value = {"data": [{"index": 1}], "usage": {"total_tokens": 19, "prompt": "private"}}
        with (patch.dict(voyage._rate_limited_until, clear=True),
              patch("axiom.ai.voyage.cooldowns.shared_retry_after", return_value=0),
              patch("axiom.ai.reranking.cloudflare.base_url", return_value="https://workers.example.test"),
              patch("axiom.ai.reranking.cloudflare.api_token", return_value="fixture credential"),
              patch("axiom.ai.reranking.cloudflare.daily_limit_reached", return_value=False),
              patch("axiom.ai.reranking.voyage.get_api_key", return_value="fixture credential"),
              patch.object(requests, "post", side_effect=[requests.ConnectionError, response]),
              self.assertLogs(provider_events.log, "INFO") as captured):
            self.assertEqual(rerank("fixture query", ["first", "second"], 1), ["second"])
        cloudflare, alternate, decision = [json.loads(row.getMessage()) for row in captured.records]
        self.assertEqual((cloudflare["provider"], cloudflare["operation"], cloudflare["outcome"]),
                         ("cloudflare", "reranking", "error"))
        self.assertEqual((alternate["provider"], alternate["outcome"], alternate["usage"]),
                         ("voyage", "ok", {"total_tokens": 19}))
        self.assertEqual((decision["event"], decision["provider"]), ("axiom.provider_fallback", "voyage"))
        self.assertNotIn("private", str(captured.output))

    def test_report_counts_separately_and_alerts_on_sustained_failure(self):
        call = {"event": "axiom.provider_call", "provider": "groq", "operation": "generation"}
        rows = [
            {**call, "timestamp": 10, "outcome": "rate_limited", "latency_ms": 100},
            {**call, "timestamp": 40, "outcome": "ok", "latency_ms": 10, "usage": {"total_tokens": 25}},
            {**call, "timestamp": 70, "outcome": "timeout", "latency_ms": 500},
            {**call, "timestamp": 90, "outcome": "ok", "latency_ms": 80, "usage": {"input_tokens": 0, "total_tokens": 15}},
            {**call, "timestamp": -1, "outcome": "error"},
            {**call, "timestamp": 101, "outcome": "error"},
            {**call, "timestamp": 50, "outcome": {}},
            {**call, "timestamp": 90, "event": "axiom.provider_fallback", "provider": "openrouter"},
        ]
        args = dict(now=100, window_seconds=100, min_calls=2, failure_fraction=0.5)
        report = provider_report(["unrelated log", "{truncated", *map(json.dumps, rows)], **args)
        self.assertEqual(report["providers"], [{
            "provider": "groq", "operation": "generation", "calls": 4,
            "outcomes": {"ok": 2, "rate_limited": 1, "timeout": 1, "error": 0}, "p95_ms": 500,
            "reported_tokens": {"input_tokens": 0, "total_tokens": 40},
            "token_reports": {"input_tokens": 1, "total_tokens": 2},
        }])
        self.assertEqual(report["fallbacks"], [{"provider": "openrouter", "operation": "generation", "count": 1}])
        self.assertEqual(report["alerts"], [{"code": "provider_failures", "provider": "groq", "operation": "generation"}])
        self.assertEqual(provider_report(map(json.dumps, rows[1:]), **args)["alerts"], [])
        self.assertEqual(queue_alerts({"oldest_ready_seconds": None, "expired_leases": 0}, 300), [])
        self.assertEqual([alert["code"] for alert in queue_alerts({"oldest_ready_seconds": 300, "expired_leases": 2}, 300)],
                         ["ingestion_queue_age", "expired_ingestion_leases"])
