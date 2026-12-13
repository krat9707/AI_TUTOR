import base64
import io
import json
import os
import re
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
import numpy as np
import requests

from axiom.ai.agents import StudyAgents
from axiom.ai.assistant import StudyAssistantHandler
from axiom.ai.embedding_cache import cache_path, model_cache_key
from axiom.ai.embeddings import CLOUDFLARE_MODEL, DIMENSIONS, EMBED_MODEL, embed_chunks, embed_query
from axiom.ai.providers import get_base_url
from axiom.ai.reranking import rerank
from axiom.ai.retrieval import RAGHelper
from axiom.media import transcribe_audio
from axiom.models import StudySession, User
from axiom.ocr import ocr_pdf
from axiom.services.document_ingestion import source_key
from axiom.services.tutoring import build_handler
from pypdf import PdfWriter


from http_fixture import CSRFClient, make_app


class StudyWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(TemporaryDirectory())
        self.root = Path(self.directory)
        self.enterContext(patch.dict(os.environ, {"VOYAGE_API_KEY": "", "LLAMA_CLOUD_API_KEY": "",
                                                 "VOYAGE_EMBED_MODEL": "", "VOYAGE_RERANK_MODEL": "",
                                                 "CLOUDFLARE_ACCOUNT_ID": "", "CLOUDFLARE_API_TOKEN": "",
                                                 "PADDLEOCR_ACCESS_TOKEN": "", "PADDLEOCR_MODEL": "",
                                                 "GROQ_API_KEY": "test-key",
                                                 "OPENROUTER_API_KEY": "test-key"}))
        self.config = {
            "TESTING": True,
            "SECRET_KEY": "test-session",
            "DATABASE_URL": f"sqlite:///{self.root / 'study.db'}",
            "UPLOAD_FOLDER": str(self.root / "uploads"),
        }

    def new_app(self):
        return make_app(self, self.config)

    def client_for(self, app=None):
        return self.enterContext(CSRFClient(app or self.new_app(), follow_redirects=False))

    def session_handler(self, db, study):
        return build_handler(study, db.get(User, study.user_id), self.config["UPLOAD_FOLDER"])

    def register_student(self, client, name="student"):
        response = client.post("/api/auth/register", json={
            "username": name, "email": f"{name}@example.test", "password": "test-password",
        })
        self.assertEqual(response.status_code, 200)

    def test_session_views_and_access(self):
        client = self.client_for()
        self.assertEqual(client.get("/dashboard").headers["location"], "/login")
        self.assertEqual(client.get("/api/user/stats").status_code, 401)
        self.register_student(client)
        for kind, marker in (("topic", 'id="study-root"'), ("youtube", 'id="study-root"'),
                             ("chat", 'id="chat-root"'), ("pdf", 'id="pdf-root"'),
                             ("audio", 'data-reader="audio"'), ("text", 'data-reader="text"')):
            with self.subTest(kind=kind):
                result = client.post("/api/session/create", json={"topic": "Algebra", "content_type": kind})
                sid = result.json()["sid"]
                response = client.get(f"/session/{sid}", follow_redirects=True)
                self.assertEqual(response.status_code, 200)
                self.assertIn(marker, response.text)
                if kind == "chat":
                    self.assertEqual(response.request.url.path, f"/chat/{sid}")
        self.register_student(client, "second")
        self.assertEqual(client.get(f"/session/{sid}").status_code, 404)
        self.assertEqual(client.post(f"/api/session/{sid}/save_notes", json={"notes": "x"}).status_code, 404)

    def test_uploaded_text_and_notes_survive_restart_and_model_switch(self):
        client = self.client_for()
        self.register_student(client)
        sid = client.post("/api/session/create", json={"topic": "Algebra"}).json()["sid"]
        url = f"/api/session/{sid}"
        upload = client.post(f"{url}/upload_doc", files={"file": ("lesson.txt", b"Linear equations")})
        self.assertEqual(upload.json()["type"], "txt")
        self.assertGreater(upload.json()["chunks"], 0)
        self.assertTrue(client.post(f"{url}/save_notes", json={"notes": "Review lesson"}).json()["ok"])
        selection = client.post("/api/user/model", json={"model_id": "openrouter_qwen"}).json()
        self.assertTrue(selection["ok"])
        self.assertEqual(selection["model_id"], "openrouter_free")
        self.assertGreater(client.get(f"{url}/data").json()["doc_count"], 0)

        restarted = self.new_app()
        with restarted.state.database.session() as db:
            study = db.query(StudySession).filter_by(sid=sid).one()
            self.assertEqual((study.content_type, study.notes), ("text", "Review lesson"))
            handler = self.session_handler(db, study)
            self.assertEqual(handler.provider, "openrouter")
            self.assertIn("Linear equations", handler.rag_helper.query("equations"))

    def test_replica_reads_latest_source_and_model_and_clear_is_durable(self):
        a, b = self.new_app(), self.new_app()
        ca, cb = self.client_for(a), self.client_for(b)
        self.register_student(ca)
        self.assertEqual(cb.post("/api/auth/login", json={"identifier": "student", "password": "test-password"}).status_code, 200)
        sid = ca.post("/api/session/create", json={"topic": "Fixture"}).json()["sid"]
        url = f"/api/session/{sid}"
        self.assertTrue(ca.post(f"{url}/upload_doc", files={"file": ("first.txt", b"Initial algebra")}).json()["ok"])
        with b.state.database.session() as db:
            first = self.session_handler(db, db.query(StudySession).filter_by(sid=sid).one())
            self.assertEqual(first.provider, "groq")
            self.assertEqual(first.rag_helper.source_text, "Initial algebra")
        self.assertTrue(ca.post("/api/user/model", json={"model_id": "openrouter_free"}).json()["ok"])
        self.assertTrue(ca.post(f"{url}/save_notes", json={"notes": "Keep my own notes"}).json()["ok"])
        self.assertTrue(ca.post(f"{url}/upload_doc", files={"file": ("second.txt", b"Replacement geometry")}).json()["ok"])
        with b.state.database.session() as db:
            second = self.session_handler(db, db.query(StudySession).filter_by(sid=sid).one())
            self.assertEqual(second.provider, "openrouter")
            self.assertEqual(second.rag_helper.source_text, "Replacement geometry")
        self.assertGreater(cb.get(f"{url}/data").json()["doc_count"], 0)
        self.assertTrue(ca.post(f"{url}/clear_docs").json()["ok"])
        with self.new_app().state.database.session() as db:
            study = db.query(StudySession).filter_by(sid=sid).one()
            self.assertEqual(study.content_type, "topic")
            self.assertFalse(study.raw_text or study.embed_key or study.transcript_json)
            self.assertEqual(study.notes, "Keep my own notes")
            self.assertIsNone(self.session_handler(db, study).rag_helper)
        loaded = cb.get(f"{url}/data").json()
        self.assertEqual(loaded["doc_count"], 0)
        self.assertEqual(loaded["notes"], "Keep my own notes")

    def test_allowlisted_creation_override_survives_restart(self):
        app = self.new_app()
        client = self.client_for(app)
        self.register_student(client)
        sid = client.post("/api/session/create", json={"topic": "Fixture", "provider": "openrouter", "model": "openrouter/free"}).json()["sid"]
        with self.new_app().state.database.session() as db:
            self.assertEqual(self.session_handler(db, db.query(StudySession).filter_by(sid=sid).one()).provider, "openrouter")

    def test_study_prompts_inject_session_details_and_source_text(self):
        client = self.client_for()
        self.register_student(client)
        sid = client.post("/api/session/create", json={
            "topic": "Linear equations", "category": "Mathematics", "knowledge_level": "beginner",
            "learning_goal": "Solve for a variable", "time_available": "2 hours", "learning_style": "auditory",
        }).json()["sid"]
        url = f"/api/session/{sid}"
        self.assertEqual(client.get(f"{url}/data").json()["style"], "auditory")

        with (
            patch.object(StudyAgents, "_make_agent", side_effect=lambda prompt, **_: (None, prompt)),
            patch.object(StudyAgents, "_direct_chat", return_value="Study guidance") as chat,
        ):
            self.assertTrue(client.post(f"{url}/analyze", json={}).json()["ok"])
            analysis = "\n".join(chat.call_args.args)
            for value in ("Linear equations", "Mathematics", "beginner", "Solve for a variable", "2 hours"):
                self.assertIn(value, analysis)
            self.assertNotIn("auditory", analysis)

            lesson = "Inverse operations undo addition and multiplication."
            upload = client.post(f"{url}/upload_doc", files={"file": ("lesson.txt", lesson.encode())})
            self.assertTrue(upload.json()["ok"])
            chat.return_value = json.dumps([{
                "question": "Which operations undo each other?",
                "options": ["Addition and subtraction", "Addition and division", "Division and subtraction", "None"],
                "answer": "A", "explanation": "They are inverse operations.",
            }])
            quiz = client.post(f"{url}/quiz", json={"difficulty": "easy", "num_questions": 1})
            self.assertTrue(quiz.json()["ok"])
            self.assertEqual(json.loads(quiz.json()["result"])[0]["answer"], "Addition and subtraction")
            system_prompt, task_prompt = chat.call_args.args
            self.assertIn("Student level: beginner", system_prompt)
            self.assertIn("exactly 1 multiple-choice", task_prompt)
            self.assertIn("Difficulty: easy", task_prompt)
            self.assertIn(lesson, task_prompt)
            self.assertIn('"answer":"Option A"', task_prompt)

    def test_youtube_session_renders_new_and_saved_markdown(self):
        client = self.client_for()
        self.register_student(client)
        sid = client.post("/api/session/create", json={"topic": "Algebra", "content_type": "youtube"}).json()["sid"]
        url = f"/api/session/{sid}"
        summary = "```markdown\n## Main ideas\n\n- **Variables**\n\n```python\nx = 3\n```\n```"
        reply = "## Tutor reply\n\n<script>example()</script>\n\n- Use **substitution**."
        with (
            patch.object(StudyAssistantHandler, "summarize_content", return_value=summary),
            patch.object(StudyAssistantHandler, "get_tutoring", return_value=reply),
        ):
            generated = client.post(f"{url}/summarize").json()
            chat = client.post(f"{url}/tutor", json={"question": "Explain x"}).json()

        page = client.get(f"/session/{sid}").text
        data = json.loads(re.search(r'<script id="study-data" type="application/json">(.*?)</script>', page).group(1))
        self.assertIn("<h2>Main ideas</h2>", data["summary"])
        self.assertIn("<h2>Tutor reply</h2>", data["messages"][-1]["html"])
        self.assertIn('<pre><code class="language-python">x = 3', data["summary"])
        self.assertNotIn("```markdown", page)
        self.assertNotIn("<script>example()</script>", page)
        self.assertEqual(generated["result"], summary)
        self.assertIn("<li><strong>Variables</strong></li>", generated["result_html"])
        self.assertEqual(chat["result"], reply)
        self.assertIn("&lt;script&gt;example()&lt;/script&gt;", chat["result_html"])

    def test_youtube_concept_explanations_render_markdown_and_structured_replies(self):
        client = self.client_for()
        self.register_student(client)
        sid = client.post("/api/session/create", json={"topic": "Algebra", "content_type": "youtube"}).json()["sid"]
        url = f"/api/session/{sid}/explain_concept"
        plain = "## Definition\n\nUse **inverse operations**."
        wrapped = "```json\n" + json.dumps({"explanation": plain}) + "\n```"
        structured = json.dumps({"concept": "Variables", "explanation": {
            "definition": "A **variable** represents a value.",
            "examples": ["Solve for x."],
            "keyTakeaway": "<script>example()</script>",
        }})
        for provider_reply in (plain, wrapped, structured):
            with self.subTest(provider_reply=provider_reply), patch.object(
                StudyAssistantHandler, "run_tutor_prompt", return_value=provider_reply,
            ):
                response = client.post(url, json={"concept": "Variables"})
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                html = data["explanation_html"]
                self.assertIn("<h2>Definition</h2>", html)
                self.assertIn("<strong>", html)
                if provider_reply == structured:
                    self.assertIn("<li>Solve for x.</li>", html)
                    self.assertIn("<h2>Key Takeaway</h2>", html)
                    self.assertIn("&lt;script&gt;example()&lt;/script&gt;", html)
                else:
                    self.assertEqual(data["explanation"], plain)

    def test_threaded_chat_renders_replies_and_keeps_raw_conversation(self):
        client = self.client_for()
        self.register_student(client)
        sid = client.post("/api/session/create", json={"topic": "Algebra", "content_type": "chat"}).json()["sid"]
        url = f"/api/session/{sid}/thread"
        tid = client.post(f"{url}/new").json()["thread_id"]
        reply = "## Solving equations\n\n| Step | Action |\n| --- | --- |\n| 1 | Isolate x |"
        with patch.object(StudyAssistantHandler, "get_tutoring", return_value=reply):
            sent = client.post(f"{url}/{tid}/chat", json={"message": "How do I solve for x?"}).json()
        loaded = client.get(f"{url}/{tid}/messages").json()["messages"]
        self.assertEqual(loaded[1]["content"], reply)
        self.assertEqual(loaded[1]["content_html"], sent["result_html"])
        self.assertIn("<table>", sent["result_html"])

    def test_migrate_old_session_and_restore_timestamped_transcript(self):
        with closing(sqlite3.connect(self.root / "study.db")) as conn, conn:
            conn.execute('CREATE TABLE "user" (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, email TEXT NOT NULL UNIQUE, password TEXT NOT NULL)')
            conn.execute('INSERT INTO "user" (id, username, email, password) VALUES (1, ?, ?, ?)', ("old-student", "old@example.test", "fixture-hash"))
            conn.execute('CREATE TABLE study_session (id INTEGER PRIMARY KEY, sid TEXT UNIQUE, user_id INTEGER NOT NULL REFERENCES "user"(id), transcript_json TEXT)')
            conn.execute("INSERT INTO study_session VALUES (1, 'older-session', 1, ?)",
                         (json.dumps([{"text": "First lesson", "start": 0}]),))
        with self.new_app().state.database.session() as db:
            session = db.get(StudySession, 1)
            self.assertEqual(session.sid, "older-session")
            self.assertEqual(session.annotations_json, "[]")
            self.assertIn("First lesson", self.session_handler(db, session).rag_helper.query("lesson"))

    def test_pdf_upload_reuses_existing_embedding_file(self):
        client = self.client_for()
        self.register_student(client)
        # Fixture uses the on-disk layout written by earlier versions of the app.
        writer = PdfWriter()
        writer.add_blank_page(width=72, height=72)
        pdf = io.BytesIO()
        writer.write(pdf)
        pdf_bytes = pdf.getvalue()
        with client.app.state.database.session() as db:
            user = db.query(User).one()
            key = source_key(user.uid, sha256(pdf_bytes).hexdigest())
        uploads = Path(self.config["UPLOAD_FOLDER"])
        cached = uploads / f"embed_{key}.npz"
        np.savez_compressed(cached, chunks=np.array(["cached lesson"]),
                            embeddings=np.ones((1, 4), dtype=np.float32), text_hash=np.array([key]))
        sid = client.post("/api/session/create", json={"topic": "Cached PDF"}).json()["sid"]
        with patch("axiom.services.document_ingestion.ocr_pdf") as ocr, \
             patch("axiom.services.document_ingestion.read_pdf_text", return_value="PDF text"):
            response = client.post(f"/api/session/{sid}/upload_doc",
                                   files={"file": ("lesson.pdf", pdf_bytes)})
        self.assertEqual(response.json()["chunks"], 1)
        ocr.assert_not_called()
        index = RAGHelper(cache_dir=str(uploads))
        self.assertTrue(index.restore_cache(key))
        self.assertEqual(index.chunks, ["cached lesson"])
        self.assertTrue(client.delete(f"/api/session/{sid}/delete").json()["ok"])
        self.assertTrue(cached.is_file())

    def test_unsafe_object_cache_is_rejected_without_deletion(self):
        uploads = self.root / "uploads"
        uploads.mkdir()
        artifact = uploads / "embed_fixture.npz"
        np.savez_compressed(artifact, chunks=np.array(["Legacy object array"], dtype=object), text_hash=np.array(["fixture"]))
        self.assertFalse(RAGHelper(cache_dir=str(uploads)).restore_cache("fixture"))
        self.assertTrue(artifact.is_file())

    def test_legacy_vectors_are_rebuilt_even_when_dimensions_match(self):
        uploads = self.root / "uploads"
        uploads.mkdir()
        cached = uploads / "embed_fixture.npz"
        old_vector = np.ones((1, DIMENSIONS), dtype=np.float32)
        new_vector = np.eye(1, DIMENSIONS, dtype=np.float32)
        np.savez_compressed(cached, chunks=np.array(["Legible scanned text"]),
                            embeddings=old_vector, text_hash=np.array(["fixture"]))

        index = RAGHelper(cache_dir=str(uploads))
        self.assertTrue(index.restore_cache("fixture"))
        self.assertIsNone(index.embeddings)
        self.assertEqual(index.query("scanned"), ["Legible scanned text"])

        with patch.dict(os.environ, {"VOYAGE_API_KEY": "test-key"}), \
             patch("axiom.ai.retrieval.embed_chunks", return_value=new_vector) as embed:
            self.assertTrue(index.restore_cache("fixture"))
            np.testing.assert_array_equal(index.embeddings, new_vector)
            self.assertTrue(index.restore_cache("fixture"))
            embed.assert_called_once_with(["Legible scanned text"], "test-key", EMBED_MODEL)
        key = model_cache_key("fixture", EMBED_MODEL, index.chunks)
        with np.load(cache_path(str(uploads), key)) as saved:
            self.assertEqual(saved["model"].item(), EMBED_MODEL)

    def test_voyage_distinguishes_document_and_query_embeddings(self):
        vector = [1.0] + [0.0] * (DIMENSIONS - 1)
        with patch("axiom.ai.embeddings.requests.post") as request:
            response = request.return_value
            response.status_code = 200
            response.json.return_value = {"data": [{"index": 0, "embedding": vector}]}
            self.assertEqual(embed_chunks(["lesson"], "key").shape, (1, DIMENSIONS))
            self.assertEqual(embed_query("question", "key").shape, (DIMENSIONS,))
        self.assertEqual([call.kwargs["json"]["input_type"] for call in request.call_args_list],
                         ["document", "query"])
        self.assertEqual(request.call_args.args[0], "https://api.voyageai.com/v1/embeddings")

    def test_voyage_429_skips_limited_model_and_resumes_after_retry_after(self):
        vector = [1.0] + [0.0] * (DIMENSIONS - 1)
        with patch.dict(os.environ, {"VOYAGE_API_KEY": "rate-limited-test", "CLOUDFLARE_ACCOUNT_ID": "acct",
                                     "CLOUDFLARE_API_TOKEN": "workers"}), \
             patch("axiom.ai.voyage._rate_limited_until", {}), \
             patch("axiom.ai.voyage.time.monotonic", return_value=100) as clock, \
             patch("axiom.ai.voyage.requests.post") as request, \
             patch("axiom.ai.reranking.cloudflare.run", side_effect=requests.ConnectionError("unavailable")):
            response = request.return_value
            response.status_code = 429
            response.headers = {"Retry-After": "15"}
            self.assertIsNone(embed_query("question", "rate-limited-test"))
            self.assertIsNone(embed_query("another question", "rate-limited-test"))
            request.assert_called_once()

            for _ in range(2):
                self.assertIsNone(rerank("question", ["First", "Second"], 1))
            self.assertEqual(request.call_count, 2)

            clock.return_value = 115
            response.status_code = 200
            response.json.return_value = {"data": [{"index": 0, "embedding": vector}]}
            np.testing.assert_array_equal(embed_query("question", "rate-limited-test"), vector)
            response.json.return_value = {"data": [{"index": 1}]}
            self.assertEqual(rerank("question", ["First", "Second"], 1), ["Second"])
            self.assertEqual(request.call_count, 4)

    def test_embedding_failover_reuses_matching_indexes_and_returns_to_cloudflare(self):
        vector = np.eye(1, DIMENSIONS, dtype=np.float32)
        cloudflare_vectors = np.vstack((vector, -vector))
        voyage_vectors = np.vstack((-vector, vector))
        index = RAGHelper(cache_dir=str(self.root))

        def query_embedding(question, key, model):
            return vector[0]

        with patch.dict(os.environ, {"VOYAGE_API_KEY": "voyage", "CLOUDFLARE_ACCOUNT_ID": "acct",
                                     "CLOUDFLARE_API_TOKEN": "workers"}), \
             patch("axiom.ai.cloudflare.daily_limit_reached", return_value=False) as limited, \
             patch("axiom.ai.retrieval.embed_chunks", side_effect=[cloudflare_vectors, voyage_vectors]) as embed, \
             patch("axiom.ai.retrieval.embed_query", side_effect=query_embedding) as query_embed, \
             patch("axiom.ai.retrieval.rerank", return_value=None):
            index._ingest(["First", "Second"], source_key="source")
            self.assertEqual(index.query("question", k=1), ["First"])
            limited.return_value = True
            self.assertEqual(index.query("question", k=1), ["Second"])
            limited.return_value = False
            self.assertEqual(index.query("question", k=1), ["First"])
            for quota_exhausted, expected in ((True, "Second"), (False, "First")):
                limited.return_value = quota_exhausted
                restarted = RAGHelper(cache_dir=str(self.root))
                self.assertTrue(restarted.restore_cache("source"))
                self.assertEqual(restarted.query("question", k=1), [expected])
        self.assertEqual([call.args[2] for call in embed.call_args_list], [CLOUDFLARE_MODEL, EMBED_MODEL])
        self.assertEqual([call.args[2] for call in query_embed.call_args_list],
                         [CLOUDFLARE_MODEL, EMBED_MODEL, CLOUDFLARE_MODEL, EMBED_MODEL, CLOUDFLARE_MODEL])

    def test_hybrid_shortlist_keeps_exact_terms_and_semantic_matches(self):
        index = RAGHelper()
        index.chunks = ["A scenic coastal road"] * 24 + ["Protocol PX-719 uses a saline rinse."]
        scores = np.asarray([1.0] + [0.5] * 23 + [0.0])
        with (patch.object(index, "_semantic_scores", return_value=scores),
              patch("axiom.ai.retrieval.rerank", return_value=None) as rank):
            result = index.query("PX-719", k=2)
        self.assertEqual(set(result), {index.chunks[0], index.chunks[-1]})
        self.assertIn(index.chunks[-1], rank.call_args.args[1])

    def test_cloudflare_daily_quota_skips_both_endpoints_until_utc_reset(self):
        vector = [1.0] + [0.0] * (DIMENSIONS - 1)
        quota = requests.Response()
        quota.status_code = 429
        quota._content = b'{"error":{"code":3036}}'
        with patch.dict(os.environ, {"VOYAGE_API_KEY": "voyage", "CLOUDFLARE_ACCOUNT_ID": "acct",
                                     "CLOUDFLARE_API_TOKEN": "workers"}), \
             patch("axiom.ai.cloudflare._exhausted_days", {}), \
             patch("axiom.ai.cloudflare.datetime") as clock, \
             patch("axiom.ai.cloudflare.requests.post") as request:
            clock.now.return_value = datetime(2026, 12, 6, tzinfo=timezone.utc)
            request.side_effect = [quota, request.return_value, request.return_value]
            self.assertIsNone(embed_query("question", "workers", CLOUDFLARE_MODEL))
            request.return_value.json.return_value = {"data": [{"index": 1}]}
            self.assertEqual(rerank("question", ["First", "Second"], 1), ["Second"])
            self.assertEqual(request.call_args.args[0], "https://api.voyageai.com/v1/rerank")

            clock.now.return_value = datetime(2026, 12, 7, tzinfo=timezone.utc)
            request.return_value.json.return_value = {"data": [{"index": 0, "embedding": vector}]}
            np.testing.assert_array_equal(embed_query("question", "workers", CLOUDFLARE_MODEL), vector)
            self.assertIn("/ai/v1/embeddings", request.call_args.args[0])

    def test_cloudflare_embedding_uses_account_endpoint_and_matches_batch_order(self):
        first = [1.0] + [0.0] * (DIMENSIONS - 1)
        second = [-1.0] + [0.0] * (DIMENSIONS - 1)
        with patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": "acct", "CLOUDFLARE_API_TOKEN": "workers"}), \
             patch("axiom.ai.cloudflare.requests.post") as request:
            request.return_value.json.return_value = {"data": [
                {"index": 1, "embedding": second}, {"index": 0, "embedding": first},
            ]}
            vectors = embed_chunks(["First", "Second"], "workers", CLOUDFLARE_MODEL)
        np.testing.assert_array_equal(vectors, [first, second])
        self.assertEqual(request.call_args.args[0], "https://api.cloudflare.com/client/v4/accounts/acct/ai/v1/embeddings")
        self.assertEqual(request.call_args.kwargs["headers"]["Authorization"], "Bearer workers")
        self.assertEqual(request.call_args.kwargs["json"], {"model": CLOUDFLARE_MODEL, "input": ["First", "Second"]})

    def test_cloudflare_reranking_and_voyage_fallback_use_the_document_indices(self):
        with patch.dict(os.environ, {"VOYAGE_API_KEY": "voyage", "VOYAGE_RERANK_MODEL": "rerank-3",
                                     "CLOUDFLARE_ACCOUNT_ID": "acct", "CLOUDFLARE_API_TOKEN": "workers"}), \
             patch("axiom.ai.reranking.requests.post") as request, \
             patch("axiom.ai.reranking.cloudflare.run", return_value={"response": [{"id": 0, "score": 0.7}]}) as workers:
            request.return_value.json.return_value = {"data": [{"index": 1}]}
            self.assertEqual(rerank("question", ["First", "Second"], 1), ["First"])
            request.assert_not_called()
            self.assertEqual(workers.call_args.args[0], "@cf/baai/bge-reranker-base")
            workers.side_effect = requests.ConnectionError("unavailable")
            self.assertEqual(rerank("question", ["First", "Second"], 1), ["Second"])
            self.assertEqual(request.call_args.kwargs["json"]["model"], "rerank-3")

    def test_cloudflare_tutor_selection_and_transcription_fallback(self):
        with patch.dict(os.environ, {"CLOUDFLARE_ACCOUNT_ID": "acct", "CLOUDFLARE_API_TOKEN": "workers"}):
            client = self.client_for()
            self.register_student(client)
            models = client.get("/api/user/models").json()["models"]
            workers_models = [model for model in models if model["provider"] == "cloudflare"]
            self.assertEqual(len(workers_models), 2)
            self.assertTrue(all(model["available"] for model in workers_models))
            result = client.post("/api/user/model", json={"model_id": "cloudflare_gemma"})
            self.assertTrue(result.json()["ok"])
            self.assertEqual(get_base_url("cloudflare"), "https://api.cloudflare.com/client/v4/accounts/acct/ai/v1")
            with patch("axiom.media._transcribe_groq", return_value=None), \
                 patch("axiom.media.cloudflare.run", return_value={"text": "Workers transcript"}) as workers:
                self.assertEqual(transcribe_audio(b"audio", "lesson.wav"), "Workers transcript")
                self.assertEqual(workers.call_args.args, ("@cf/openai/whisper-large-v3-turbo",
                                                         {"audio": "YXVkaW8=", "task": "transcribe"}))

    def test_llamaparse_takes_over_when_paddle_fails(self):
        source = self.root / "fixture.pdf"
        source.write_bytes(b"mock PDF")
        seen = []
        figure = b"\xff\xd8\xfffixture"

        def parse_response(request):
            if request.url.path == "/chart.jpg":
                seen.append("FIGURE")
                self.assertNotIn("Authorization", request.headers)
                self.assertEqual(request.extensions["sni_hostname"], "assets.example")
                return httpx.Response(200, content=figure)
            seen.append(request.method)
            self.assertEqual(request.headers["Authorization"], "Bearer test-key")
            if request.method == "POST":
                self.assertTrue(request.url.path.endswith("/parse/upload"))
                self.assertIn(b'"tier": "cost_effective"', request.read())
                return httpx.Response(200, json={"id": "test-job"})
            self.assertTrue(request.url.path.endswith("/parse/test-job"))
            if seen.count("GET") == 1:
                return httpx.Response(200, json={"job": {"status": "RUNNING"}})
            return httpx.Response(200, json={
                "job": {"status": "COMPLETED"},
                "markdown": {"pages": [{"page_number": 2, "success": True, "markdown": "Scanned lesson"}]},
                "images_content_metadata": {"images": [{"filename": "chart.jpg", "page_number": 2,
                                                        "presigned_url": "https://assets.example/chart.jpg"}]},
            })

        build_client = httpx.Client
        address = (None, None, None, "", ("93.184.215.14", 443))
        with (patch.dict(os.environ, {"PADDLEOCR_ACCESS_TOKEN": "test-token", "LLAMA_CLOUD_API_KEY": "test-key",
                                      "AXIOM_OCR_ASSET_HOSTS": "assets.example"}),
              patch("axiom.ocr._paddle_pages", side_effect=OSError("Paddle unavailable")),
              patch("axiom.ocr.time.sleep"), patch("axiom.ocr_assets.socket.getaddrinfo", return_value=[address]),
              patch("axiom.ocr.httpx.Client", side_effect=lambda **options:
                    build_client(transport=httpx.MockTransport(parse_response), **options))):
            parsed = ocr_pdf(str(source))
        self.assertEqual(seen, ["POST", "GET", "GET", "FIGURE"])
        self.assertEqual(parsed["pages"], [{"index": 1, "markdown": "Scanned lesson", "images": [
            {"id": "chart.jpg", "image_base64": base64.b64encode(figure).decode(), "top_left_x": None,
             "top_left_y": None, "width": None, "height": None},
        ]}])

    def test_paddleocr_uses_ai_studio_jobs_and_signed_results(self):
        source = self.root / "fixture.pdf"
        source.write_bytes(b"synthetic PDF")
        seen = []
        figure = b"\x89PNG\r\n\x1a\nfixture image"

        def respond(request):
            seen.append(request.url.path)
            if request.url.host == "paddleocr.aistudio-app.com":
                self.assertEqual(request.headers["Authorization"], "Bearer test-token")
                if request.method == "POST":
                    self.assertIn(b"PP-StructureV3", request.read())
                    self.assertIn(b"synthetic PDF", request.read())
                    return httpx.Response(200, json={"code": 0, "data": {"jobId": "test-job"}})
                if seen.count(request.url.path) == 1:
                    return httpx.Response(200, json={"code": 0, "data": {"state": "running"}})
                return httpx.Response(200, json={"code": 0, "data": {
                    "state": "done", "resultUrl": {"jsonUrl": "https://assets.example/result.jsonl"},
                }})
            self.assertNotIn("Authorization", request.headers)
            self.assertEqual(request.headers["Host"], "assets.example")
            self.assertEqual(request.extensions["sni_hostname"], "assets.example")
            if request.url.path == "/figure.png":
                return httpx.Response(200, content=figure)
            return httpx.Response(200, text=json.dumps({"result": {"layoutParsingResults": [
                {"markdown": {"text": "Scanned lesson", "images": {
                    "figure.png": "https://assets.example/figure.png",
                }}},
            ]}}) + "\n")

        build_client = httpx.Client
        address = (None, None, None, "", ("93.184.215.14", 443))
        with (patch.dict(os.environ, {"PADDLEOCR_ACCESS_TOKEN": "test-token", "AXIOM_OCR_ASSET_HOSTS": "assets.example"}),
              patch("axiom.ocr.time.sleep"), patch("axiom.ocr_assets.socket.getaddrinfo", return_value=[address]),
              patch("axiom.ocr.httpx.Client", side_effect=lambda **options: build_client(transport=httpx.MockTransport(respond), **options))):
            parsed = ocr_pdf(str(source))
        self.assertEqual(seen, ["/api/v2/ocr/jobs", "/api/v2/ocr/jobs/test-job",
                                "/api/v2/ocr/jobs/test-job", "/result.jsonl", "/figure.png"])
        self.assertEqual(parsed["pages"], [{"index": 0, "markdown": "Scanned lesson", "images": [
            {"id": "figure.png", "image_base64": base64.b64encode(figure).decode()},
        ]}])
