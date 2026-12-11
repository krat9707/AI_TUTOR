# Axiom

Axiom is an AI study app that brings course materials, tutoring, and practice questions into one workspace. Students can work through a lecture, ask about something they didn’t understand, and test themselves on the same material.

**Live demo** · _Hosted link coming soon_

## Project goal

Deliver an industry-grade AI tutor with implementation specifications and verified release criteria. Preserve the six learner workflows and access to saved work. Improve the application and replace legacy implementations as better architecture becomes available. [Project goals and release gates](GOALS.md)

The frontend work adds a responsive React and TypeScript study workspace built with Vite, with accessible motion, same-origin APIs and a reversible migration for each page. Its acceptance criteria include keyboard and touch use, reduced motion, fresh and reopened sessions, and browser parity across all six modes. [Frontend research and implementation plan](FRONTEND_PLAN.md)

## Axiom in action

Say you’re studying for a database exam. Upload your PDF lecture notes, select a paragraph about indexes, and ask the tutor to explain it with an example. Then generate a quiz from the same notes to see what you can answer on your own.

## Features

- **Start with what you have.** Upload a PDF or text file, paste a passage, record or upload audio, or add a YouTube link. You can also start a topic-based study session or open a chat.
- **Study alongside the source.** Read and highlight a PDF next to the tutor, follow a transcript while listening to audio, or jump to a timestamp in a YouTube lesson.
- **Review and practice.** Generate a summary, choose a quiz difficulty, or take a timed exam in the study viewer.
- **Pick up where you left off.** Save your own notes and reopen past sessions from **History**.

## How it works

Axiom uses **Python, FastAPI, and SQLAlchemy** for the migrated backend routes. The Flask bridge serves the remaining routes and renders **Jinja** templates. **JavaScript** handles browser interactions, and **PDF.js** displays documents.

1. **Prepare the material.** Axiom extracts text from PDFs, uses OCR for scanned pages when configured, transcribes audio, and fetches YouTube transcripts. [File uploads](axiom/routes/documents.py) · [YouTube transcripts](axiom/routes/youtube.py)
2. **Find relevant passages.** When a student asks about a source, Axiom retrieves relevant excerpts and sends them to the selected model with the question. This is retrieval-augmented generation (RAG). Search uses Cloudflare or Voyage embeddings when available and falls back to BM25 keyword search. [Retrieval](axiom/ai/retrieval.py) · [Tutor prompts](axiom/ai/prompts.yaml)
3. **Save progress.** SQLAlchemy stores accounts, sessions, notes, and interactions in SQLite by default. PostgreSQL is supported and required for production configuration. Uploaded files and cached indexes are stored on disk so the app can reopen the material later. [Data models](axiom/models.py) · [Session restoration](axiom/services/tutoring.py)

## Run locally

You’ll need Git, Python 3.11 or later, and Poetry.

```sh
git clone https://github.com/krat9707/AI_TUTOR.git
cd AI_TUTOR
poetry install -E asgi
cp .env.example .env
poetry run python -c "import secrets; print(secrets.token_hex(32))"
```

Uncomment `SECRET_KEY` in `.env` and paste the generated key. Add `GROQ_API_KEY` for the default tutor and audio transcription. You can explore the interface without a model key. The template also lists the settings for YouTube transcripts, PDF OCR, Google sign-in, and other providers. [Environment template](.env.example)

```sh
# Run schema migrations once before starting (on a backup first for existing data).
poetry run python -m axiom.migrations upgrade
poetry run python run.py
```

Start the document worker in another terminal in the same project:

```sh
poetry run python -m axiom.worker
```

PDF uploads and pasted/uploaded text use this worker. The browser shows job progress and can reopen a pending session after a refresh.

Open Axiom in your browser and create an account to reach the dashboard. [Open the local app](http://127.0.0.1:5000)

### ASGI runtime

The local launcher starts FastAPI through Uvicorn. To run Uvicorn directly on another local port, use the same app factory.

```sh
poetry run uvicorn axiom.asgi:create_asgi_app --factory --host 127.0.0.1 --port 5051
```

FastAPI handles all API endpoints, Google sign-in, and access to saved audio and PDF files. Flask still renders HTML pages and serves static assets through the ASGI bridge. Both use the same signed session cookie. If this environment uses PostgreSQL, install both extras with `poetry install -E asgi -E postgres`.

`AXIOM_TUTOR_CONCURRENCY` controls concurrent native generation requests per ASGI process. Its default is 8. Tutor requests return their database connection before calling providers. Generated writes reacquire a connection and check that the source revision is still current.

## Tests

```sh
poetry run python scripts/test_offline.py
node --test tests/test_ingestion_client.mjs
```

The browser tests verify History filters and account isolation across all six session modes. They cover PDF processing, saved highlights, and the OCR text fallback. They also reopen an audio recording and a YouTube transcript with its saved summary. The suite uses a temporary SQLite database and runs on Chromium, Firefox, and WebKit.

```sh
npm --prefix tests/browser ci --omit=optional --ignore-scripts
npm --prefix tests/browser exec -- playwright install --only-shell chromium firefox webkit
npm --prefix tests/browser test
```

Run `AXIOM_BROWSER_ASGI=1 npm --prefix tests/browser test` to exercise the same browser journeys through ASGI after installing the `asgi` extra.

### HTTP security configuration

Local development defaults to `AXIOM_ENV=development`. Production must explicitly set `AXIOM_ENV=production`, a strong stable `SECRET_KEY`, comma-separated exact `AXIOM_TRUSTED_HOSTS` and HTTPS ingress. If Google sign-in is enabled, specify the registered trusted HTTPS `GOOGLE_REDIRECT_URI`. State-changing browser API requests use `X-CSRF-Token` from the page's meta tag and the shared `axiomFetch` helper. Reload a page after authentication changes to obtain its new session token. The controls are preliminary. See the [release gates](GOALS.md) for remaining work.

### Database configuration

`DATABASE_URL` defaults to the local `instance/axiom.db` SQLite database. Schema upgrades are explicit, versioned, and transactional; starting the web application does not mutate the schema. Use `poetry run python -m axiom.migrations status` to check it. The initial revision adopts compatible existing SQLite schemas without deleting rows; an inconsistent or unrecognized legacy schema is rejected instead of silently repaired. Back up the SQLite database and its uploads before upgrading.

PostgreSQL uses the `postgresql+psycopg://` dialect. Install the locked driver with `poetry install -E postgres`. Production requires PostgreSQL with `sslmode=verify-full`, in addition to the HTTP security configuration. Set `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, and `DB_POOL_TIMEOUT` to size the per-process connection pool. Budget connections across web and worker processes.

With `initdb` and `pg_ctl` on your PATH, run `poetry run python scripts/test_postgres.py` to rehearse the transfer on a disposable local cluster. The rehearsal checks schema upgrades, transfer rollback, saved content, and new records after migration. Install the ASGI extra as well to verify PostgreSQL concurrency during generation.

### Migration rehearsal and document jobs

The relational transfer command `poetry run python -m axiom.migrations copy-sqlite --source /path/to/backup.db` requires an explicitly configured, already-migrated, empty `DATABASE_URL` target. It copies a consistent read-only SQLite snapshot, checks each table's row counts and digests, preserves primary keys/password hashes and refuses a nonempty destination or active ingestion jobs. It does not transfer media or caches; do not perform a live cutover based on relational data alone.

Web and worker must point to the same database and `AXIOM_UPLOAD_DIR` (defaults to the project's `uploads/` path). The current local filesystem spool is private to the service, and not yet a cloud object-store adapter. PDF/TXT jobs report durable queued/running/succeeded/failed/cancelled status, lease/heartbeat, bounded retries, and source-generation fencing. Upload status is restricted to its owning account and session. Terminal staged inputs are reconciled after a grace period. Published-file garbage collection and migration to private cloud storage are still required. New source cache keys include a full content digest and stable account identity; existing legacy cache records have not been migrated. Audio/YouTube use fenced source replacement but remain synchronous.

Liveness: `/health/live`; database readiness: `/health/ready`. These do not measure worker availability or provider health. Do not deploy this interim implementation as a production-ready release.
