# Axiom

Axiom is a Flask study app. Students sign in, open a space from the dashboard, and study a topic, chat thread, PDF, text passage, audio lecture, or YouTube video. History reopens saved spaces. The profile page manages account details and avatars.

## Run locally

From the project root, install the locked dependencies and run the existing launcher.

```sh
poetry install
poetry run python run.py
```

The launcher uses port 5000 by default. On a local run it attempts to clear the selected port before starting Flask. To start the same app directly with Flask, run `poetry run flask --app app run`. WSGI servers can load `app:app`. Deployments that install with pip can use `requirements.txt`.

Set `SECRET_KEY` in the environment or a local `.env` file for persistent login sessions. Set `GROQ_API_KEY` for the default tutor and Whisper audio transcription, `OPENROUTER_API_KEY` for the free model router, and `VOYAGE_API_KEY` for Voyage retrieval. Explicit OpenAI tutor requests use `OPENAI_API_KEY`. Google sign-in uses `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and an optional `GOOGLE_REDIRECT_URI`.

### Retrieval and Cloudflare Workers AI

Set `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` in `.env` to enable Workers AI. Use an account-scoped token with Workers AI access. `CLOUDFLARE_API_KEY` is also accepted for the token. GLM 4.7 Flash and Gemma 4 26B then appear as selectable tutors. Cloudflare Whisper Large V3 Turbo handles transcription if Groq is unavailable or the request fails.

Workers AI BGE-M3 is the primary embedding model. Voyage is the fallback. `VOYAGE_EMBED_MODEL` accepts `voyage-4-lite` (default), `voyage-4`, `voyage-4-large`, or `voyage-code-4`. The app builds or reuses a matching document index before comparing a query's vectors. BM25 is available when neither embedding provider works.

Workers AI BGE Reranker Base reranks the shortlisted passages first. Voyage `rerank-3-lite` is the fallback. Set `VOYAGE_RERANK_MODEL=rerank-3` for the full model. When both rerankers are unavailable, retrieval keeps its original ordering.

When Cloudflare reports that the account has used its daily free allocation, the app skips Workers AI retrieval calls until the quota resets at midnight UTC. If the Voyage fallback also returns HTTP 429, the app skips new requests to that Voyage model for its `Retry-After` interval, or 60 seconds if no interval is provided.

Voyage lists an initial free token allowance for these models. Cloudflare Workers AI has a shared daily free allocation across its models. [Voyage pricing](https://docs.voyageai.com/docs/pricing) · [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/)

### Scanned PDFs

Set `PADDLEOCR_ACCESS_TOKEN` in `.env` or your deployment environment to enable [Baidu AI Studio PaddleOCR](https://ai.baidu.com/ai-doc/AISTUDIO/Mml7n69e7). The app uploads PDFs to the official AI Studio API and retrieves the parsed page Markdown and figures. The default model is `PP-StructureV3`. Set `PADDLEOCR_MODEL` to choose another AI Studio document parsing model.

Set `LLAMA_CLOUD_API_KEY` to enable LlamaParse when Baidu AI Studio is unavailable or cannot read the PDF. If neither service returns text, pypdf tries to read the PDF's text layer.

## How a study session works

| Step | Code | What happens |
| --- | --- | --- |
| Open a space | `axiom/routes/pages.py`, `sessions.py` | The dashboard creates a session with the student's topic, learning preferences, and model. Its content type determines which viewer opens. |
| Add study material | `axiom/routes/documents.py`, `axiom/ocr.py`, `axiom/media.py` | PDFs use a cached index, PaddleOCR, LlamaParse, or pypdf. Text files and pasted passages are read directly. Audio uses a cached transcript, Groq Whisper, or Workers AI Whisper, with a 25 MB upload limit for new transcriptions. YouTube transcripts come from Supadata using a personal key or the comma-separated `SUPADATA_KEYS` pool. |
| Find source passages | `axiom/ai/retrieval.py`, `embeddings.py`, `embedding_cache.py`, `reranking.py` | Retrieval uses Voyage, Workers AI, or BM25. Model-tagged caches preserve text for re-embedding, and a reranker can reorder the shortlisted passages. |
| Study and ask questions | `axiom/routes/chat.py`, `study.py`, `axiom/ai/` | The assistant combines the session profile, retrieved passages, and task prompts. Resource suggestions use DDGS to search available web search backends. Provider selection lives in `providers.py`, agent construction in `agents.py`, and prompt templates in `prompts.yaml`. |
| Resume a session | `axiom/models.py`, `axiom/handlers.py` | SQLite stores users, session content and interactions. Session handlers live in memory. They rebuild on demand using saved content and the owner's current model preference. |

## Project layout

- `app.py` exposes the Flask app. `axiom/__init__.py` configures it, registers the HTTP routes, and runs the existing additive SQLite migration.
- `axiom/auth.py` handles the signed-in user and session ownership. `axiom/routes/account.py` handles sign-in, OAuth, profiles, model preferences, and account statistics.
- `templates/` contains the Jinja views. `static/js/` and `static/css/` contain their scripts and styles. Text and audio use the same reader, with audio playback in `audio_player.js` and text-to-speech in `read_aloud.js`. PDF, chat, and topic/YouTube views have their own scripts.
- The browser uses vanilla JavaScript for API requests, Marked for Markdown, PDF.js for PDF viewing, and browser media and speech APIs for recording and playback. GSAP, Lucide, and the dashboard's Tailwind and Three.js assets are loaded by the templates.
- `instance/axiom.db` holds the SQLite database. `uploads/` holds source files, OCR figures, transcripts, and embedding caches. Profile images live in `static/avatars/`. These directories contain runtime data.
- `.github/workflows/ping.yml` calls the deployment's `/ping` endpoint.

Run the regression tests against temporary databases and uploads with `poetry run python -m unittest discover -s tests`.
