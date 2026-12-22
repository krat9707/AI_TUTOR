# Axiom

Axiom is an AI study app that brings course materials, tutoring, and practice questions into one workspace. Students can work through a lecture, ask about something they didn’t understand, and test themselves on the same material.

**Live demo** · https://axiom-staging.centralindia.cloudapp.azure.com/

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

Axiom uses **Python, FastAPI, and SQLAlchemy** for the backend. FastAPI renders **Jinja** templates and serves static assets. **JavaScript** handles browser interactions, and **PDF.js** displays documents.

1. **Prepare the material.** Axiom extracts text from PDFs, uses OCR for scanned pages when configured, transcribes audio, and fetches YouTube transcripts. [File uploads](axiom/services/uploads.py) · [YouTube transcripts](axiom/services/youtube.py)
2. **Find relevant passages.** When a student asks about a source, Axiom retrieves relevant excerpts and sends them to the selected model with the question. This is retrieval-augmented generation (RAG). Search combines embedding similarity with BM25 keyword ranking, then reranks the shortlist when a provider is available. Cloudflare BGE-M3 and BGE Reranker Base are first, Voyage is the fallback, and BM25 still works during an embedding outage. [Retrieval](axiom/ai/retrieval.py) · [Tutor prompts](axiom/ai/prompts.yaml)
3. **Save progress.** SQLAlchemy stores accounts, sessions, notes, and interactions in SQLite by default. PostgreSQL is supported and required for production configuration. Study media uses local disk or private S3-compatible storage. [Data models](axiom/models.py) · [Session restoration](axiom/services/tutoring.py)

## Run locally

You’ll need Git, Python 3.11 or later, Poetry, and Node.js 24 or later.

```sh
git clone https://github.com/krat9707/AI_TUTOR.git
cd AI_TUTOR
poetry install
npm --prefix frontend ci
npm --prefix frontend run build
cp .env.example .env
poetry run python -c "import secrets; print(secrets.token_hex(32))"
```

Uncomment `SECRET_KEY` in `.env` and paste the generated key. Add `GROQ_API_KEY` for the default tutor and audio transcription. You can explore the interface without a model key. The template also lists the settings for YouTube transcripts, PDF OCR, Google sign-in, and other providers. [Environment template](.env.example)

```sh
# Run schema migrations once before starting (on a backup first for existing data).
poetry run python -m axiom.migrations upgrade
poetry run python run.py
```

The local launcher starts the ingestion worker with the web server. When running Uvicorn directly, start the worker in another terminal in the same project:

```sh
poetry run python -m axiom.worker
```

PDF, audio, pasted or uploaded text, and YouTube imports use this worker. The dashboard shows YouTube progress in a bottom toast and opens the study space after extraction succeeds. History can reopen a pending import after a refresh.

OCR result and figure downloads use verified HTTPS connections pinned to public addresses. Set `AXIOM_OCR_ASSET_HOSTS` to the comma-separated delivery hostnames for a deployment that uses an explicit allowlist. Redirects are refused. Each result is limited to 24 MiB, and each job can attempt up to 64 figure downloads of 4 MiB each with a shared 24 MiB figure budget. An unavailable figure can be skipped while retaining extracted text. [OWASP server-side request forgery prevention](https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html) · [HTTPCore TLS hostname extension](https://www.encode.io/httpcore/extensions/)

Open Axiom in your browser and create an account to reach the dashboard. [Open the local app](http://127.0.0.1:5000)

### ASGI runtime

The local launcher starts FastAPI through Uvicorn. To run Uvicorn directly on another local port, use the same app factory.

```sh
poetry run uvicorn axiom.asgi:create_asgi_app --factory --host 127.0.0.1 --port 5051
```

FastAPI handles the web application, including pages, static assets, Google sign-in, and protected media. The signing key and session format carry over across the runtime cutover. For PostgreSQL, use `poetry install -E postgres`.

Each ASGI process runs up to 8 concurrent generation requests by default (`AXIOM_TUTOR_CONCURRENCY`). Up to 16 additional requests can wait for a slot (`AXIOM_TUTOR_QUEUE_SIZE`) for at most 5 seconds (`AXIOM_TUTOR_QUEUE_WAIT_SECONDS`). Set the queue size to `0` for immediate rejection when all generation slots are busy. A full or expired queue returns HTTP `503`, error code `tutor_busy`, and `Retry-After: 1`. Study API requests that time out acquiring a database connection return `503` with `database_busy`. Tutor requests return their database connection before calling providers, and generated writes reacquire a connection and check the source revision before publishing. [HTTP 503 and Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#name-503-service-unavailable)

## Dashboard and History

Dashboard and History use React. Start a chat, study a topic, paste text, import a YouTube video, upload a PDF or text file, or record or upload audio. Recent spaces shows the ten newest sessions. History lists all six study modes and supports search, filters, and space deletion. Open the account menu for Profile and sign-out.

Rebuild with `npm --prefix frontend run build` after frontend edits and restart the web server. Ship the whole `static/frontend/` directory including the hidden `.vite/manifest.json` with each release. For a rollback, redeploy the previous application and its matching frontend build together. The History cutover uses the existing account and session data.

## Tests

```sh
poetry run python scripts/test_offline.py
node --test tests/test_ingestion_client.mjs
```

Install `poetry install -E s3 --with storage-test` to include the isolated S3 integration tests. They verify separate web and worker directories, owner-only ranged media reads, publication retries, and the media copy command.

The browser tests create all six session modes from Dashboard and reopen saved work from History. They also cover account isolation, mobile navigation, reduced motion, deletion, PDF highlights and OCR, audio playback, and YouTube import recovery. The default suite uses a disposable SQLite database and local files and runs on Chromium, Firefox, and WebKit.

```sh
npm --prefix tests/browser ci --omit=optional --ignore-scripts
npm --prefix tests/browser exec -- playwright install --only-shell chromium firefox webkit
npm --prefix tests/browser test
```

Run the same browser suite against a disposable PostgreSQL cluster and an S3 emulator with the PostgreSQL utilities on your PATH.

```sh
poetry install -E postgres -E s3 --with storage-test
AXIOM_BROWSER_POSTGRES=1 AXIOM_BROWSER_S3=1 npm --prefix tests/browser test
```

### Retrieval evaluation

CI runs an offline retrieval check over synthetic PDF, text, audio, and YouTube excerpts. The fixture covers exact identifiers, paraphrases, and questions that need multiple passages. It reports the share of labeled evidence in the top three results (recall@3), the average reciprocal rank of the first relevant result (MRR@3), and warm ranking latency. It uses predetermined embeddings and makes zero provider calls. Model-specific cache tests simulate a Cloudflare quota switch, a process restart, and recovery back to Cloudflare.

```sh
poetry run python scripts/evaluate_retrieval.py --check
```

Add `--pgvector` for a comparison against PostgreSQL full-text search and exact vector search in a disposable cluster. Install `poetry install -E postgres`, place `initdb` and `pg_ctl` on `PATH`, and make pgvector available to that PostgreSQL installation. With PostgreSQL 18 or later, `--extension-dir` can point to a separate directory containing the `extension/` subdirectory. `--chunks-per-source` controls corpus size. Axiom uses local hybrid ranking in the application. [pgvector hybrid search](https://github.com/pgvector/pgvector#hybrid-search) · [PostgreSQL extension search paths](https://www.postgresql.org/docs/18/extend-pgxs.html)

Each source can submit up to four embedding batches at a time. A failed batch stops later submissions. Sources above `AXIOM_MAX_EMBEDDING_CHUNKS` (4,096 by default) remain searchable using BM25 and the existing short-list reranker. This keeps their full text available for study while bounding hosted embedding work. Set the same value for web and worker processes.

### Tutor answer evaluation

CI asks 12 questions through the authenticated tutor endpoint against synthetic PDF, text, audio, and YouTube sources. It checks for required excerpts in the prompt, expected facts in the answer, and acknowledgment when the source lacks the answer. Controls verify that the rubric rejects unsupported replies and accepts answers that correctly distinguish a historical value from the current one. The default run uses a disposable database, local retrieval, and predetermined replies with network access blocked.

```sh
poetry run python scripts/evaluate_answers.py --check
poetry run python scripts/evaluate_answers.py --corpus multi-section --check
```

The multi-section corpus includes separate lessons, adjacent examples with different numbers, and operational details that compete for retrieval. For a live quality sample, opt in with a configured model ID. The synthetic sources go to configured providers and use their quota. `--show-answers` includes replies for human review. Review live replies for claims beyond the facts and contradictions defined in the rubric.

```sh
poetry run python scripts/evaluate_answers.py --corpus multi-section --live-model groq_qwen --show-answers > answers.json 2> provider-events.log
```

### Provider cooldowns

The web app and ingestion worker share observed provider cooldowns through the database. Cloudflare error `3036` pauses Workers AI for the configured account until midnight UTC. A temporary capacity error leaves the next Cloudflare request eligible. Voyage cooldowns are separate for each credential, endpoint, and model. A Voyage `429` uses `Retry-After` in seconds or HTTP-date format, defaults to 60 seconds for a missing or invalid value, and caps the recorded wait at seven days. [Cloudflare Workers AI errors](https://developers.cloudflare.com/workers-ai/platform/errors/) · [Cloudflare reset time](https://developers.cloudflare.com/workers-ai/platform/pricing/) · [Voyage rate limits](https://docs.voyageai.com/docs/rate-limits) · [HTTP Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#name-retry-after)

Inspect the shared cooldowns for the configured account and models from a shell with the app's database and provider configuration.

```sh
poetry run python -m axiom.worker --provider-status
```

The command reads the database without contacting provider endpoints. A wait of `0` means there is no active recorded cooldown for that configured scope, and `null` means it is unconfigured. Expired cooldowns use the same cleanup as the request budgets in schema version 6.

### Provider usage and operations checks

Web and worker processes emit JSON lines to stderr for generation, retrieval, transcription, and OCR. Each measurement includes provider, operation, latency, outcome, and available usage fields. The structured events omit credentials, source text, prompts, replies, and learner identifiers. A call is counted at the application boundary. SDK retries are included in elapsed time, and OCR measures one parse workflow. Fallback decisions are counted separately. Set `AXIOM_PROVIDER_EVENTS=0` to disable these lines.

Run the report on raw web and worker logs or pass `--logs -` for stdin. Add `--queue` to read the ingestion queue from the configured database. `--check` exits with status 1 when any alert fires. By default, provider failures alert when at least 25% of calls fail in both halves of a 15-minute window, with at least five calls in each half. The queue alerts when a ready job has waited five minutes, a running job has an expired lease, or pending jobs or input bytes reach 90% of their configured capacity. Provider thresholds and the queue age are configurable with `--help`.

```sh
poetry run python -m axiom.operations --logs web.log worker.log --queue --check
```

The report totals provider-reported tokens and counts how many calls supplied each usage field. Check provider dashboards for billed spend and reconcile those figures with staging traffic. Pricing units and usage fields vary by provider and operation. [Workers AI pricing](https://developers.cloudflare.com/workers-ai/platform/pricing/) · [Voyage reranker usage](https://docs.voyageai.com/reference/reranker-api)

### HTTP security configuration

Local development defaults to `AXIOM_ENV=development`. Production must explicitly set `AXIOM_ENV=production`, a strong stable `SECRET_KEY`, comma-separated exact `AXIOM_TRUSTED_HOSTS` and HTTPS ingress. If Google sign-in is enabled, specify the registered trusted HTTPS `GOOGLE_REDIRECT_URI`. State-changing browser API requests send the page's `X-CSRF-Token` to the same origin. Reload a page after authentication changes to obtain its new token. The controls are preliminary. See the [release gates](GOALS.md) for remaining work.

Axiom enforces a Content Security Policy on HTML pages. Scripts, API requests, and the PDF.js worker are restricted to the app origin. The policy blocks inline JavaScript and allows WebAssembly for PDF decoding. It permits the YouTube player, Google Fonts, HTTPS images in rendered study material, and inline styles used by the current interface. The PDF worker has its own policy for scripts and fetches. [MDN Content Security Policy](https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/CSP) · [MDN style attributes](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/style-src-attr)

Schema version 7 gives sign-ins a 12-hour server-side lifetime shared by web replicas. The database stores a digest of each browser token. Signing out revokes that browser's session, and changing a password issues a fresh session for the current browser and revokes the other logins. Apply the explicit schema migration before restart. Users with cookies issued before schema version 7 need to sign in again. [OWASP session management guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html)

Google sign-in attempts expire after ten minutes and can be consumed once across replicas. The application keeps the PKCE verifier server-side. The worker prunes expired browser sessions and Google sign-in attempts in batches. [Google OpenID Connect reference](https://developers.google.com/identity/openid-connect/reference)

### Shared request limits

All web replicas with the same database and `SECRET_KEY` share these request budgets. Each budget starts with the configured burst and replenishes evenly over its window. Exhaustion returns HTTP `429` and `Retry-After` in seconds. Login counts requests from the client network and from the account together. A known account's username and email share one budget. Authenticated tutor, password-change, and source-import requests count against the learner's own budget. [HTTP 429](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Status/429)

| Setting | Default burst | Window | Applies to |
| --- | ---: | --- | --- |
| `AXIOM_LOGIN_NETWORK_BURST` | 120 | 1 minute | Password sign-in per client network |
| `AXIOM_LOGIN_ACCOUNT_BURST` | 10 | 1 minute | Password sign-in per account or unrecognized identifier |
| `AXIOM_SIGNUP_NETWORK_BURST` | 30 | 1 hour | Password registration per client network |
| `AXIOM_OAUTH_NETWORK_BURST` | 60 | 1 minute | Separate Google start and verified-state callback budgets per network |
| `AXIOM_PASSWORD_BURST` | 6 | 1 minute | Password changes per learner |
| `AXIOM_TUTOR_REQUEST_BURST` | 24 | 1 minute | Generation requests per learner |
| `AXIOM_SOURCE_REQUEST_BURST` | 12 | 1 minute | PDF, text, audio, and YouTube imports and retries per learner |

The application uses the client address from ASGI, with IPv4 per address and IPv6 grouped by `/64`. When deploying behind ingress, configure Uvicorn to accept forwarded addresses only from the trusted proxy. The database retains keyed digests and refill times, and the worker deletes expired entries in batches. Reads, notes, and routine progress polling use their existing paths. [Uvicorn trusted proxy settings](https://uvicorn.dev/deployment/)

### Database configuration

`DATABASE_URL` defaults to the local `instance/axiom.db` SQLite database. Schema upgrades are explicit, versioned, and transactional; starting the web application does not mutate the schema. Use `poetry run python -m axiom.migrations status` to check it. The initial revision adopts compatible existing SQLite schemas without deleting rows; an inconsistent or unrecognized legacy schema is rejected instead of silently repaired. Back up the SQLite database and its uploads before upgrading.

For an older schema, run `poetry run python -m axiom.migrations upgrade` before restarting the web and worker. Schema version 6 introduced the short-lived request budget table. SQLite-to-PostgreSQL transfer copies learner records and ingestion jobs, and the new database starts with fresh request budgets and provider cooldowns.

PostgreSQL uses the `postgresql+psycopg://` dialect. Install the locked driver with `poetry install -E postgres`. Production requires PostgreSQL with `sslmode=verify-full`, in addition to the HTTP security configuration. Set `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, and `DB_POOL_TIMEOUT` to size the per-process connection pool. Budget connections across web and worker processes.

With `initdb` and `pg_ctl` on your PATH, run `poetry run python scripts/test_postgres.py` to rehearse the transfer on a disposable local cluster. The rehearsal checks schema upgrades, transfer rollback, saved content, and new records after migration. It also checks PostgreSQL concurrency during generation.

### Capacity rehearsal

CI drives a synthetic tutor burst, study reads, note saves, and text uploads against the ASGI app and disposable PostgreSQL. It checks that excess tutor requests get a retry response, uploads retry after an admission refusal, database connections return after pressure, and independent workers drain the durable queue. The report includes p50 and p95 latency, queue depth, upload admission retries, upload throughput while draining, and peak database connections. It uses in-process HTTP and a deterministic provider delay.

```sh
poetry run python scripts/rehearse_capacity.py
poetry run python scripts/rehearse_capacity.py --learners 64 --active 6 --waiting 12 \
  --workers 4 --db-pool 8 --provider-ms 80
```

### Migration rehearsal and source jobs

The relational transfer command `poetry run python -m axiom.migrations copy-sqlite --source /path/to/backup.db` requires an explicitly configured, already-migrated, empty `DATABASE_URL` target. It copies a consistent read-only SQLite snapshot, checks each table's row counts and digests, preserves primary keys and password hashes, and refuses a nonempty destination or active ingestion jobs. Pair the database transfer with the media and avatar copies below.

Web and worker must point to the same database. PDF, text, audio, and YouTube jobs report durable status, use renewable leases and bounded retries, and publish against the current source revision. The owning account can reopen a pending session to follow progress. YouTube quota failures can be retried from the same session after updating the Supadata key.

The web process accepts up to eight concurrent multipart uploads by default. `AXIOM_UPLOAD_CONCURRENCY` sets the limit. When slots are full, the server returns HTTP 503 with `Retry-After` before reading the new upload body. The source upload client retries that response up to twice. The 32 MiB request cap applies to PDF and text forms, including multipart headers. Audio and avatar files have limits of 25 MB and 5 MiB, respectively. Incomplete forms and mismatched PDF or audio signatures are rejected before a source job is queued. [OWASP file upload guidance](https://cheatsheetseries.owasp.org/cheatsheets/File_Upload_Cheat_Sheet.html)

#### Personal Supadata keys

Schema version 8 removes the legacy plaintext personal keys. Stop older web and worker processes and apply the migration before starting the updated app. Learners can enter personal keys again through Profile or the YouTube retry prompt. The shared `SUPADATA_KEYS` pool can continue to be configured through the environment.

```sh
poetry install
poetry run python -m axiom.migrations upgrade
```

To enable personal keys, set `AXIOM_CREDENTIAL_KEY` to a base64url-encoded secret generated from 32 random bytes. Use the same secret on the web replicas and workers within one environment. Preserve it separately from the database backup to read encrypted keys after a restore. Each environment should have its own encryption key. The SQLite transfer copies accounts and study content. Learners can enter their personal key in the destination environment. Previously stored plaintext keys may still exist in older backups. [Authenticated encryption](https://cryptography.io/en/latest/hazmat/primitives/aead/#cryptography.hazmat.primitives.ciphers.aead.AESGCM)

#### Shared queue capacity and recovery

Schema version 9 enforces one active ingestion job per study space. Across replicas, the queue admits up to 128 pending jobs and 1 GiB of active input bytes by default. Each learner can have up to four jobs in progress. Counts include queued, delayed, and running jobs. Replacing the pending source in a space reuses its slot and accounts for the new file size. Set the same `AXIOM_INGESTION_MAX_JOBS`, `AXIOM_INGESTION_MAX_ACCOUNT_JOBS`, and `AXIOM_INGESTION_MAX_BYTES` values on all web replicas. [PostgreSQL advisory locks](https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS) · [SQLite partial indexes](https://sqlite.org/partialindex.html)

A learner at their limit receives HTTP 429. A full shared queue returns HTTP 503. Both responses include `Retry-After`. The browser retries shared-capacity refusals for file uploads up to twice. Apply `poetry run python -m axiom.migrations upgrade` before restarting the web and worker processes.

Inspect the queue from a shell with the worker's database configuration.

```sh
poetry run python -m axiom.worker --queue-status
```

The read-only command reports ready uploads, jobs in retry delay, running jobs, expired leases, and the input bytes across active jobs. `expired_leases` is a subset of `running`. `oldest_ready_seconds` measures how long the oldest ready upload has been eligible to run and is `null` when the ready queue is empty. The snapshot uses the database alone and contains aggregate counts and timing.

The standalone worker finishes its current import when it receives `SIGTERM`, then exits and leaves later jobs queued. Set the deployment's stop grace period to accommodate active imports. If the platform force-stops the process before the import finishes, another worker can recover the job after its lease expires, within the job's retry budget. [Docker container stop](https://docs.docker.com/reference/cli/docker/container/stop/)

### Study media storage

By default, both processes use the same `AXIOM_UPLOAD_DIR`, which defaults to `uploads/`. Separate hosts can use the same private bucket and prefix with independent local cache directories.

1. Install `poetry install -E postgres -E s3` for the web and worker.
2. Configure `AXIOM_S3_BUCKET`, `AXIOM_S3_PREFIX`, and `AWS_DEFAULT_REGION` on both. Set `AXIOM_S3_ENDPOINT_URL` for a compatible service with a custom endpoint. Give each deployment its own prefix.
3. Use workload credentials with object read, write, and delete access under that prefix and bucket listing scoped to the prefix. Keep the bucket private. Axiom authorizes PDF and audio requests before streaming them through its existing media URLs. [S3 permissions](https://docs.aws.amazon.com/service-authorization/latest/reference/list_s3.html) · [S3 Block Public Access](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html)

By default Axiom uses `PutObject` with `If-None-Match: *` to reject writes to existing keys. Backblaze B2 returned HTTP 501 for this operation in staging. For B2, set `AXIOM_S3_WRITE_MODE=postgresql` on web, workers, and media transfer commands. This mode locks each object key in PostgreSQL, checks whether the object already exists, and uses ordinary `PutObject` for new keys. Give the application its own private bucket prefix and route every writer for that prefix through the same PostgreSQL database. Direct bucket writes bypass this coordination. Keep backup archives in a separate prefix. [S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html) · [Backblaze Put Object](https://www.backblaze.com/apidocs/s3-put-object)

Run the bucket preflight against the candidate credentials, prefix, and write mode. It checks duplicate rejection, scoped listing, file integrity, ranged reads, and deletion using one temporary object under `.preflight/`. The PostgreSQL mode requires the same database connection used by web and workers.

```sh
poetry run python -m axiom.storage_transfer --check-bucket
```

For a local-to-bucket cutover, pause web writes and stop workers before copying. Keep the source directory and mount it read-only into the transfer container. With the current database and destination bucket configured, run:

```sh
poetry run python -m axiom.storage_transfer --source /path/to/current/uploads
```

Add `--avatars-dir /path/to/current/avatars` to copy and verify referenced uploaded profile photos in the bucket's `avatars/` namespace. Set `AXIOM_S3_AVATARS=1` on web after the copy to serve and replace those photos through the existing `/static/avatars/` URLs. For a backup to local disk, pass `--avatars-dir /path/to/backup/avatars` with `--restore-to` to include the bucket-backed photos. For a disk fallback, restore the paired avatar directory and clear `AXIOM_S3_AVATARS`.

To archive bucket media or prepare local media fallback, point the command at the database and bucket from the same recovery point:

```sh
poetry run python -m axiom.storage_transfer --restore-to /path/to/private/media
```

Both directions verify referenced PDF and audio files, OCR figures, and active job inputs. They check size and SHA-256, refuse mismatched existing objects, and can resume a partial copy. Back up the profile avatar directory separately. It defaults to `static/avatars/` outside the container and can be set with `AXIOM_AVATAR_DIR`. Embedding caches can be rebuilt. The worker cleans up terminal staged inputs and replaced or cleared media.

### Private storage audit

Run the audit with the matching app database and private bucket prefix or local media directory. The read-only report checks for missing saved media, missing active upload inputs, and active inputs with an unexpected size. It also counts unreferenced worker media at least 24 hours old. `--check` returns a failure status when it finds a reference problem. `--show-keys` includes file keys, which can contain uploaded filenames. Run the audit with writes paused when you need a stable recovery snapshot.

```sh
poetry run python -m axiom.storage_audit --check
```

Review the audit before removing orphans. Run a bounded cleanup after verifying the database and storage pair and pausing cutover or restore work. The command blocks deletion if it detects a reference problem. It checks each file's age, committed references, and current worker lease again before deleting. Cleanup is limited to recognizable worker-generated PDF, audio, and OCR files. Legacy filenames, caches, avatars, and staged inputs stay outside this cleanup. S3 version history follows the bucket's lifecycle policy. [Amazon S3 delete markers](https://docs.aws.amazon.com/AmazonS3/latest/userguide/DeleteMarker.html)

```sh
poetry run python -m axiom.storage_audit --delete-orphans 50
```

### Database and media cutover procedure

1. Pause learner writes and drain active ingestion on SQLite. Stop workers, take a consistent SQLite backup, and retain the matching uploads and avatars in private storage. Account and study records can be copied, and learners sign in again after switching databases.
2. Migrate an empty PostgreSQL database, run `copy-sqlite` against the SQLite backup, and run `storage_transfer --source` against the original uploads with the new database and bucket configured. Verify an existing account, all six study modes, and authenticated PDF and audio playback before opening writes. Before PostgreSQL accepts learner writes, rollback can use the matching SQLite backup, local uploads and avatars, and previous application release.
3. After enabling writes on PostgreSQL, quiesce web writes and workers before taking a paired backup. Use `pg_dump --format=custom` and archive the matching bucket objects with `storage_transfer --restore-to`, including staged inputs for any pending jobs. Retain the avatar copy alongside the backup. [PostgreSQL pg_dump](https://www.postgresql.org/docs/current/app-pgdump.html)
4. Restore the dump into a fresh PostgreSQL database with `pg_restore --single-transaction --exit-on-error`. To restore bucket storage, import the matching media archive into a fresh bucket or prefix with `storage_transfer --source`. For local media fallback, keep the recovered PostgreSQL database, set `AXIOM_UPLOAD_DIR` to the matching media directory, and clear `AXIOM_S3_BUCKET` on web and workers. Rotate `SECRET_KEY` across the recovered web replicas before accepting traffic so cookies revoked after the backup cannot regain access. Restore avatars, run `python -m axiom.storage_audit --check` against the recovered pair, and check owner access, media playback, and job status before resuming workers and learner writes. This recovery path preserves changes saved after cutover. [PostgreSQL pg_restore](https://www.postgresql.org/docs/current/app-pgrestore.html)

Run the isolated rehearsal after building the frontend and placing `initdb`, `pg_ctl`, `pg_dump`, and `pg_restore` on your `PATH`:

```sh
poetry install -E postgres -E s3 --with storage-test
poetry run python scripts/rehearse_cutover.py
```

The rehearsal creates a temporary PostgreSQL cluster and uses synthetic learner data. The default mode uses an in-process S3 emulator. Use `--media-backend local` for the shared-disk fallback, where web and worker share one persistent media directory and the database role selects its own schema. That mode needs only the `postgres` extra. Both modes test rollback before writes, restore of work saved after cutover, and recovery after an interrupted worker's lease expires.

To rehearse against hosted PostgreSQL, have the database administrator create two empty databases owned by the rehearsal role, `axiom_rehearsal_source` and `axiom_rehearsal_restore`. Run the rehearsal from a host with access to PostgreSQL and a matching PostgreSQL client major version. Use a trusted CA and `sslmode=verify-full`. Give the script the source URL on standard input from a private file. It rejects other database names and checks that both databases are empty before seeding either one. The hosted databases retain the synthetic data for inspection.

```sh
poetry run python scripts/rehearse_cutover.py --hosted --media-backend local \
  --recordings 48 --recording-mib 8 < /path/to/private-rehearsal-url
```

Add synthetic recordings to exercise backup and restore at a larger media volume. The JSON report records the database and schema versions, media bytes and object counts, and elapsed time for import, backup, restore, and workspace verification.

```sh
poetry run python scripts/rehearse_cutover.py --recordings 24 --recording-mib 4 --report recovery-report.json
poetry run python scripts/rehearse_cutover.py --media-backend local --recordings 48 --recording-mib 8 --report disk-recovery-report.json
```

### Staging deployment

Build an image from the release commit with `docker build -t axiom:staging .`. The image includes the locked backend, Vite manifest and assets, and local PDF.js files. It uses an unprivileged user and omits local environment files, uploads, and avatars. Use the same image for the web service, ingestion worker, and migration job. [Docker multi-stage builds](https://docs.docker.com/build/building/multi-stage/)

1. Provision a staging-only PostgreSQL database, private bucket and prefix, and HTTPS hostname. Inject the staging `DATABASE_URL`, stable `SECRET_KEY`, `AXIOM_TRUSTED_HOSTS`, and S3 settings into the deployment. Use `sslmode=verify-full` and mount the database CA bundle for `sslrootcert` when the provider requires one. Mount persistent avatar storage at `/var/lib/axiom/avatars` on every web replica, writable by UID `10001`. Keep the upload directories local to each replica when using a shared bucket. [PostgreSQL client certificate verification](https://www.postgresql.org/docs/current/libpq-ssl.html)
2. Run `python -m axiom.migrations upgrade` once as a release job. Start the web service with the image's default command on port `8000` and start the separate worker with `python -m axiom.worker`. Use `/health/live` for web liveness and `/health/ready` for database readiness. Configure the proxy and its probes to preserve the allowed staging `Host`. Terminate TLS at the ingress, redirect public HTTP to HTTPS, and limit `FORWARDED_ALLOW_IPS` to the ingress addresses when accepting proxy headers. [Uvicorn proxy settings](https://uvicorn.dev/deployment/)
3. If staging uses Google sign-in, inject the staging OAuth client ID and secret and register the exact HTTPS `/auth/google/callback` URI in the Google console. Use a designated staging test account for the browser sign-in. [Google OAuth redirect URIs](https://developers.google.com/identity/protocols/oauth2/web-server)
4. Run the read-only ingress check after deployment. Include `--google` for OAuth and `--http-redirect-from` when public HTTP is available. Then roll through the six study modes with a synthetic account, reopen its work, verify PDF and audio playback from the private bucket, and confirm that a second account cannot access the media. Verify the worker consumes queued uploads with its own workload identity. Run the [cutover procedure](#database-and-media-cutover-procedure) on representative synthetic data and record the backup and restore duration.

#### Google sign-in for staging

In Google Auth Platform, configure the staging OAuth app with an External audience in Testing and the `openid`, `email`, and `profile` scopes. Create a separate **Web application** client for staging. Register `https://<staging-host>/auth/google/callback` as its authorized redirect URI. Axiom exchanges the code on the server, so Authorized JavaScript origins can be empty. [Google consent settings](https://developers.google.com/workspace/guides/configure-oauth-consent) · [Google web OAuth client setup](https://developers.google.com/identity/oauth2/web/guides/get-google-api-clientid)

Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and the exact `GOOGLE_REDIRECT_URI` in the private service environment and recreate the web container. Run the ingress verifier with `--google`. Then use a designated Google account with an email distinct from existing password accounts, complete the consent flow, and confirm that the callback opens the dashboard. Repeat sign-in to confirm the same account reopens. Axiom prevents automatic linking to a password account by email.

#### Single-host Compose deployment

`deploy/staging.compose.yml` runs migration, web, and worker from the same release image with hosted PostgreSQL and object storage. It binds the web port to loopback for an HTTPS proxy on the host. The worker has ten minutes to finish an active job when stopped. Use Docker Compose 2.30 or later for the raw service environment file. [Compose service environment files](https://docs.docker.com/reference/compose-file/container-spec/#env_file)

Keep the runtime credentials in a private file outside the repository. Set `DATABASE_URL` with `sslmode=verify-full`, `SECRET_KEY`, `AXIOM_TRUSTED_HOSTS`, and the private `AXIOM_S3_BUCKET` and `AXIOM_S3_PREFIX` in that file. Include OAuth and provider settings as needed. The manifest sets `PGSSLROOTCERT` to the mounted CA path. Use the same hostname in `AXIOM_TRUSTED_HOSTS`, `AXIOM_STAGING_HOST`, and the reverse proxy `Host` header.

Prepare the deployment inputs in a separate file and substitute the actual image reference and host paths. Use the registry digest for a repeatable rollout, and prepare the avatar directory so UID `10001` can write to it.

```dotenv
AXIOM_STAGING_IMAGE=axiom:staging
AXIOM_STAGING_HOST=staging.example.com
AXIOM_STAGING_SERVICE_ENV=/srv/axiom-staging/runtime.env
AXIOM_STAGING_DB_CA=/srv/axiom-staging/postgres-ca.pem
AXIOM_STAGING_AVATARS=/srv/axiom-staging/avatars
```

```sh
staging() {
  docker compose --project-name axiom-staging --env-file /srv/axiom-staging/deployment.env \
    -f deploy/staging.compose.yml "$@"
}
staging config --quiet
staging run --rm migrate
staging up -d --wait --wait-timeout 90
```

For a schema-changing upgrade, pause learner traffic and stop the web and worker before running the backup and migration. Keep the previous image reference with the backup. Roll back the application against the same database only when the previous image supports its schema. Use the paired database, media, and avatar recovery procedure when the schema differs. After the new deployment accepts writes, recover against a backup that includes those writes.

#### Weekly Azure backups

Use a dedicated private B2 backup bucket and a separate key scoped to that bucket. On the VM, keep `B2_BACKUP_BUCKET`, `B2_BACKUP_ENDPOINT` (the HTTPS S3 endpoint), `AWS_ACCESS_KEY_ID`, and `AWS_SECRET_ACCESS_KEY` in `/srv/axiom-staging/backup-b2.env` with mode `600`. The job rejects the live media bucket as a destination. Set `AWS_DEFAULT_REGION` if the region cannot be read from the Backblaze endpoint. [Backblaze application keys](https://www.backblaze.com/docs/cloud-storage-application-keys)

Keep the private recovery key in an off-VM location you control. Copy only the corresponding public `age` or SSH Ed25519 recipient file to `/srv/axiom-staging/backup-recipients.txt`. Install `age` on the VM and pull the PostgreSQL 18 tools image with `docker pull postgres:18-trixie`. The client major version must support the hosted server. [age key formats](https://manpages.debian.org/trixie/age/age.1.en.html) · [PostgreSQL 18 pg_dump](https://www.postgresql.org/docs/18/app-pgdump.html)

Install `deploy/staging-backup.sh` on the VM as `/srv/axiom-staging/backup.sh`, `axiom/backup_archive.py` as `/srv/axiom-staging/backup-archive.py`, and copy the service and timer to `/etc/systemd/system/`. Run `sudo systemctl daemon-reload` and `sudo systemctl start axiom-staging-backup.service` to verify the first run. After verifying recovery, enable `axiom-staging-backup.timer` for Sundays at 22:00 UTC (Mondays at 03:30 India time). The web and worker stop during capture to keep the database, files, and avatars in sync. They restart before encryption and off-VM upload. Do not overlap a rollout with the backup capture. The archive contains a custom PostgreSQL dump, referenced media and active inputs, and referenced avatars. Review retention on the dedicated backup bucket as usage grows. [Backblaze lifecycle rules](https://www.backblaze.com/docs/cloud-storage-lifecycle-rules)

For a restore rehearsal, download an archive using the backup bucket credentials and `python -m axiom.backup_archive download snapshots/<archive-name>.tar.age /private/path/snapshot.tar.age`, which verifies its recorded checksum. Decrypt with `age --decrypt -i /path/to/private-recovery-key -o /private/path/snapshot.tar /private/path/snapshot.tar.age`. Extract into an empty private directory. Restore `database.dump` into an empty, isolated PostgreSQL database with `pg_restore --single-transaction --exit-on-error --no-owner --no-privileges`. Use the same application-role schema/search path as the original. Point a recovery web process at the extracted `media/` and `avatars/` directories, clear the bucket options for that process, and give it a fresh signing key. Check saved work, access boundaries, media playback, avatars, and active ingestion before accepting traffic. Preserve the app's personal-credential encryption key separately if those encrypted credentials must remain readable.

#### Post-deployment checks

```sh
poetry run python scripts/verify_staging.py https://staging.example.com \
  --http-redirect-from http://staging.example.com --google
```

The verifier checks HTTPS certificate validation, liveness and database readiness, the login script, Content Security Policy, HSTS, private caching and session cookies, and the Google redirect and cancellation when requested. Complete Google consent and sign-in in a browser to verify the provider exchange. The local companion `poetry run python scripts/test_staging.py` exercises production mode on loopback with real HTTPS and PostgreSQL certificate verification after the frontend is built. With a simulated Google provider it checks PKCE exchange, sign-in after a web restart, and callback replay rejection. It requires `openssl`, `initdb`, and `pg_ctl` on `PATH` and the PostgreSQL extra installed.

Run the authenticated check with two dedicated staging accounts. Supply `AXIOM_STAGING_OWNER_LOGIN`, `AXIOM_STAGING_OWNER_PASSWORD`, `AXIOM_STAGING_OBSERVER_LOGIN`, and `AXIOM_STAGING_OBSERVER_PASSWORD` through the environment. The check creates and reopens six temporary workspaces, confirms saved notes and media access, and removes the workspaces it created. PDF and text exercise the deployed worker on every run. Supply audio and YouTube fixtures to cover those imports as well. Import can consume configured provider quota. The JSON output lists the modes and imports exercised.

```sh
poetry run python scripts/verify_staging_study.py https://staging.example.com \
  --pdf /path/to/synthetic-lesson.pdf --audio /path/to/synthetic-lesson.wav \
  --youtube 'https://youtu.be/VIDEO_ID'
```

Schedule the operations check with the staging alert destination after verifying web and worker events in their shared log stream. Run it against the same deployed configuration so queue checks use the staging database.

```sh
staging logs --since 15m --no-log-prefix --no-color web worker | \
  staging exec -T web python -m axiom.operations --logs - --queue --check
```

Liveness: `/health/live`; database readiness: `/health/ready`. These do not measure worker availability or provider health. Do not deploy this interim implementation as a production-ready release.
