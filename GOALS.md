# Axiom project goals

Ship an industry-grade AI tutor with a documented architecture, tested learner workflows, and verifiable release criteria. Use this file for cross-session handoffs and update it when the owner changes direction or a release gate is verified.

## Product scope

- Keep topic study, free-form chat, PDF study, text study, audio study, and YouTube study available. Preserve the learner's ability to reopen their source material, notes, annotations, transcripts, summaries, practice material, and conversation history wherever those features apply.
- For backend services, AI, data storage, and integrations, the owner authorizes independent rewrites and architectural improvements that preserve the intended results. Schemas, wire contracts, providers, and prompts can change. Verify affected learner workflows with representative fixtures.
- The owner considers the current migration data disposable. During the migration, existing database records, caches, indexes, and vector data may be deleted, reset, or rebuilt as needed. Fresh fixture data can be used to verify persistence, reopening, and recovery.
- Replace obsolete implementations and remove temporary adapters after their replacements are verified. Intermediate local builds may break during the rewrite. Keep production release and recovery procedures verifiable.

## Engineering priorities

- **FastAPI.** The web application runs on FastAPI, including APIs, sign-in, HTML and static assets. Continue consolidating typed HTTP contracts, async I/O for compatible integrations, bounded execution for synchronous work, and durable jobs for lengthy operations.
- **PostgreSQL.** Use constraints, transactions, row-level locks, and indexes to enforce ownership and consistency and support concurrent workers. Verify schema transitions, import, rollback, and multi-worker behavior against PostgreSQL. Evaluate pgvector with tenant-scoped hybrid retrieval and measure answer quality, latency, and cost before cutover. Keep SQLite available for import and lightweight checks while it is useful.
- **Infrastructure and integrations.** PDF, text, audio, and YouTube use durable source jobs. Staged inputs, PDF/audio playback files, and OCR figures can use private S3-compatible storage across replicas. Follow the automated database and media rehearsal with a staging cutover against hosted PostgreSQL and a real private bucket behind production-like ingress. Improve provider failover, distributed quota handling, recovery, and monitoring. Prove that these paths hold as concurrency and data volume grow.
- **Learner experience.** Dashboard runs on React by default. Build the Vite assets before starting FastAPI. React History opens all six modes, supports keyboard and mobile navigation, and can delete an individual space with confirmation. Sign-in, registration, and Profile run on React and TypeScript. Landing and About render on the server, with TypeScript handling Landing interactions. Standalone chat uses React and TypeScript with the current chat and quiz layout. Topic and YouTube share a React workspace for tutoring, notes, summaries, practice, timed exams, and YouTube source tools. Text and Audio share a React reader with selection tools, chapters, highlights, and mode-specific playback. Highlights are available when reopening a session in the same browser tab. PDF study runs on React with a locally bundled PDF.js viewer, OCR and figures, saved highlights and chat, and the shared study tools. The frontend cutover rehearsal covered all six modes and verified saved work through rollback and redeploy. CI exercises the browser suite with SQLite and local files, then with PostgreSQL and an S3 emulator. Preserve accessible keyboard, touch, and reduced-motion support. Improve tutoring quality, feedback, grounding, and practice as opportunities are validated. Cover both fresh and reopened sessions.

## UI implementation agreement

- Leave the current Dashboard as it stands. For each future UI migration, use that screen’s existing appearance, layout, controls, interactions, and behavior as the baseline. Only change the design or add UI features when the owner explicitly requests them. This supersedes earlier redesign and animation plans.
- Rewrite the existing UI logic in clean, maintainable React and TypeScript. Keep rendering, state, and API calls easy to change independently. Share components where behavior genuinely overlaps.
- Verify parity against the original screen on desktop and mobile, including keyboard and touch interactions, error states, and reopening saved work. These UI constraints apply only to frontend work.

## Release gates

- Exercise the six workflows in a browser and verify that migrated accounts and saved work reopen correctly.
- Verify tenant isolation, authentication and session security, upload handling, egress controls, safe content rendering, and abuse limits.
- Rehearse PostgreSQL and media migration, backup and restore, worker failures and retries, production rollout, and rollback.
- Measure retrieval and tutoring quality, provider costs and reliability, concurrent throughput, tail latency, pool saturation, and queue depth. Record operating targets and production deployment decisions.

## Frontend cutover evidence

- The candidate opened an account and saved topic created by the archived `0abc8bd` release. The archive reopened six spaces created in the candidate, and a note saved during rollback survived redeployment. The rehearsal used one disposable SQLite database and upload directory.
- History screenshots at 1440 × 1000 and 390 × 844 matched the predecessor's React preview with the same library and reduced motion. The browser matrix covers Chromium 160, Firefox 162, and WebKit 27.2 with deterministic provider fixtures. Production ingress, a real bucket, real devices, and assistive technology remain release checks.

## Database and media cutover evidence

- `scripts/rehearse_cutover.py` runs in CI against disposable PostgreSQL and an S3 emulator. It verifies that migrated accounts sign in again and reopen all six modes, checks ownership and saved work, and verifies PDF and audio range responses. It switches back to the SQLite snapshot before accepting new learner writes.
- The PostgreSQL restore into a fresh database and bucket retains a note and recording saved after cutover. Local media fallback recovers an interrupted upload from its archived input once its lease expires. The original claim cannot publish after recovery.
- The extended local rehearsal loaded 24 additional synthetic recordings (96 MiB) and archived 28 media objects and one staged input. Backup took about 0.22 seconds and restore about 0.40 seconds on local PostgreSQL 18.6 and the S3 emulator. The script emits JSON measurements. Hosted database and object-storage timings still need to be recorded.
- The shared-disk rehearsal mirrors Azure staging by using a PostgreSQL role-owned schema and one media directory for web and worker. On disposable PostgreSQL 18.6 it archived 384 MiB of synthetic recordings, 52 media objects, and one active input. Backup took 0.49 seconds and restore took 0.64 seconds. All six workspaces, avatars, and the interrupted import recovered. CI now exercises both media backends.
- The hosted rehearsal used two dedicated Azure PostgreSQL 18.7 databases over verified TLS through the staging VM's SSH tunnel. It archived 52 media objects, including 384 MiB of synthetic recordings, and one active input. Backup took 5.30 seconds, restore took 5.93 seconds, and restored workspace verification took 12.56 seconds. All six modes, avatars, ownership checks, post-cutover notes, and the interrupted import passed. Media and avatar copies ran on the Mac running the rehearsal. These timings cover hosted PostgreSQL and local media, with VM-disk and object-storage recovery timing still open.
- Backblaze B2 is the selected off-VM backup destination. From Azure staging, the existing B2 credentials successfully uploaded a uniquely named synthetic archive, downloaded it, verified its SHA-256 checksum, recovered its contents, and removed the test object. Scheduled encrypted backups and recovery from a paired PostgreSQL and media archive remain to be verified.
- Azure staging backs up to a separate private B2 bucket every Monday at 03:30 India time (Sunday at 22:00 UTC). The job captures a paired PostgreSQL dump, referenced media and active inputs, and uploaded avatars, then resumes web and worker service before encrypting and uploading. The first live archive was downloaded from B2, checksum-verified, decrypted with the off-VM key, and restored into isolated PostgreSQL with two accounts, two workspaces, and zero integrity errors. There were no media or avatar references in that live snapshot. The encrypted synthetic rehearsal covered all six modes, media, avatars, ownership checks, and an interrupted import. Public staging and the Google OAuth redirect passed after the backup.
- `python -m axiom.storage_audit --check` checks saved media and active inputs on local storage or a private bucket prefix. The opt-in cleanup handles aged abandoned worker files and rechecks current references and leases before removal. Recovery verification runs the read-only audit after restoring data. Tests cover legacy files, running leases, a new reference during cleanup, missing objects, and paginated S3 listing. Hosted storage permissions and lifecycle remain staging checks.
- `python -m axiom.storage_transfer --check-bucket` tests conditional create, overwrite prevention, range reads, and cleanup without a database connection. The fixture verifies that a provider that accepts a duplicate conditional write fails the check and that the disposable object is removed.

## Staging deployment evidence

- The same container image packages the ASGI web process, ingestion worker, migration CLI, and frontend. CI includes an image build and runtime check. The staging runbook covers process startup, health probes, ingress, and persistent avatar storage.
- The loopback staging test uses the production app settings with real HTTPS and PostgreSQL certificate verification. It checks anonymous ingress, avatar persistence across restart, and the Google authorization redirect and cancellation. With a simulated Google provider, it verifies PKCE, completes sign-in after a web restart, and rejects a replayed callback.
- The worker CLI reports ready uploads, retry delays, running jobs, and expired leases from a read-only database snapshot.
- During a planned worker shutdown, `SIGTERM` lets the current import finish and leaves later uploads queued for the next worker.
- The single-host staging manifest packages explicit migration, web readiness, and worker shutdown around one image reference. Docker Compose 2.39.4 validated its configuration. The authenticated HTTPS check reopened all six workspaces, ran the separate ingestion worker on PDF, text, audio, and YouTube fixtures, verified range requests and tenant isolation, and removed the temporary spaces. This run used local PostgreSQL over verified TLS, local media, and fixture responses for audio and YouTube.
- The Azure staging VM runs image `axiom:c6ab288`, built from the full committed source with the project Dockerfile. It runs a separate web process and worker. Its Azure PostgreSQL server is in India South Central, with the VM in Central India. The database role connects over verified TLS and owns the `axiomapp` schema at revision 9. Its default schema resolves through the role name in PostgreSQL's search path.
- The hosted loopback check signed in with disposable accounts, reopened six workspaces, verified tenant isolation, and processed PDF and text through the separate worker. It verified PDF byte-range responses using a private disk directory mounted into both containers. The disk fallback uses an additional Compose file in the private deployment directory.
- Azure staging now uses Backblaze B2 for live ingestion inputs and study media. A direct S3 request with `If-None-Match: *` reproduced HTTP 501 `NotImplemented` even with the `Expect` header removed. The B2 mode uses ordinary uploads, an object existence check, and per-key PostgreSQL advisory locks shared by the web and worker. Two PostgreSQL writers and a hosted bucket preflight verified duplicate rejection. The cutover found zero referenced media files and zero active inputs to copy. The previous local deployment settings and uploads remain available for recovery. After switching, two disposable accounts verified all six workspace types, PDF/text/audio ingestion, exact PDF and audio byte ranges, and tenant isolation. Public HTTPS and Google OAuth redirect and cancellation also passed.
- Uploaded profile photos now use B2's dedicated avatar namespace through the existing application URLs. The cutover found zero old uploaded photo references and zero local avatar files. A disposable account verified upload, replacement, sign-in persistence, anonymous GET and HEAD behavior, and a checksum-verified backup copy. The synthetic account and both B2 image versions were removed. The transfer command can include referenced avatars in a paired media backup.
- Azure staging now serves public HTTPS through Caddy, with the Axiom port bound to loopback. The external check verified the certificate, HTTP redirect, security headers, and anonymous entry flow. Two disposable accounts reopened all six workspace types over HTTPS. The worker imported PDF and text, and the observer was denied access to the owner's PDF range request.
- Live provider checks through public HTTPS verified a Groq tutor reply, Groq transcription and byte-range playback of a synthetic recording, and Supadata transcript extraction for the user's public regression video. They used temporary accounts and workspaces, which were removed after verification.
- On the Azure VM, Cloudflare and Voyage independently returned valid 1,024-dimensional embeddings and ranked the expected result first on a synthetic question. Cloudflare tutoring and LlamaParse extraction from an image-only PDF passed through the public staging app. The replacement OpenRouter key passed authentication and a formatted tutor reply returned in 3.1 seconds on a retry. Two earlier requests spent roughly 85 and 104 seconds in generation and outlasted the test clients' timeouts. Keep OpenRouter Free latency separate from the Groq baseline.
- The owner confirmed successful Google sign-in on public Azure staging and accepted tutor and retrieval quality based on their testing. Scheduled off-VM backups are enabled. A timed restore of a populated hosted media snapshot remains to be measured.

## Browser security policy evidence

- HTML pages enforce a Content Security Policy that blocks inline JavaScript, confines scripts and API requests to the app origin, and prevents other sites from framing Axiom. The bundled PDF worker has a separate policy for same-origin fetches and WebAssembly decoding.
- The browser suite exercises policy enforcement, PDF rendering and annotations, and YouTube initialization, retry, and playback controls. The local HTTPS staging check also verifies the policy on the login page. Confirm the delivered headers and real YouTube playback through hosted ingress.
- The Python lockfile was updated for published dependency advisories. A fresh installation with the PostgreSQL, S3, and storage test dependencies reported zero known advisories in `pip-audit`. The frontend production dependency scan also reported zero. [PyPA audit tool](https://github.com/pypa/pip-audit) · [Agno advisory and affected versions](https://github.com/advisories/GHSA-82m5-3pcp-hccq)

## Retrieval evaluation evidence

- Source search combines local BM25 and same-model vector ranks before reranking. Cloudflare remains the first provider for embeddings and reranking, with Voyage as fallback. The private source cache stores each embedding model independently so a quota switch and worker restart can reuse both sets of vectors.
- On 12 synthetic questions at both 128 and 2,048 chunks per source, recall@3 was 100% for local hybrid and the pgvector candidate, 75% for BM25, and 66.7% for vectors alone. The hybrid MRR@3 was 0.75, matching BM25. CI checks the synthetic recall improvement.
- At 2,048 chunks per source, warm p95 was about 0.22 ms for local hybrid and 6.8 ms for exact pgvector plus PostgreSQL full-text search over a local socket on PostgreSQL 18.6 and pgvector 0.8.7. Both SQL rankings were scoped by tenant, source, revision, and model. Keep local hybrid active while staging evaluates real embedding and tutor answer quality, provider spend, and concurrent latency on representative study material.
- Hosted document embedding submits at most four batches per source at a time and stops further submissions after failure. Sources above the configurable 4,096-chunk threshold retain their full text and use BM25 with the existing short-list reranker. Synthetic tests verify batch order and search of text near the end of an over-limit source.
- The multi-section answer corpus tests competing measurements, examples, and instructions in PDF, text, audio, and YouTube sources. One live run with local disposable application data passed all 12 questions using Groq generation and Cloudflare retrieval. All required excerpts reached the tutor prompts. Median request time was 1.91 seconds, with a 3.08-second maximum. CI exercises both corpora with eight negative and two positive rubric controls. This sample leaves representative learner material and concurrent hosted traffic to be evaluated.

## Capacity and overload evidence

- The web process bounds active generation, queue length, and queue wait independently of ordinary study requests. Full and expired tutor queues and exhausted database pools return retryable HTTP 503 responses. PostgreSQL integration tests cover database exhaustion during publication and verify that a learner's saved notes survive.
- The 64-learner rehearsal held 6 active tutor calls and 12 queued, returned 46 retry responses, and accepted a retry after draining. Four ingestion consumers completed all 64 uploads on their first attempt, at about 114 uploads per second while draining. With an 80 ms simulated provider delay, p95 was about 181 ms for study reads, 117 ms for note saves, and 834 ms for upload completion. Peak database usage reached 8 web connections and 4 worker connections. CI runs the 24-learner variant.
- This baseline uses in-process HTTP, local PostgreSQL, and synthetic text uploads. Staging still needs throughput and latency measurements with ingress, hosted storage, real providers, and representative source sizes before setting production SLOs.
- A repeat of the 64-learner local rehearsal completed all uploads with the four workers. It returned 46 tutor overload responses and 224 retryable upload admissions. Study-read p95 was 69 ms, note-save p95 was 80 ms, and upload-completion p95 was 7.67 seconds, including admission retries. The public staging HTTPS check passed independently.

## Shared rate limit evidence

- SQLite and PostgreSQL atomically replenish and consume request budgets for sign-in, sign-up, Google OAuth, password changes, tutor generation, and source imports. Web replicas with a shared database and signing key use the same counters. Operations over budget receive `429` and `Retry-After`.
- Synthetic verification covered username and email aliases, requests from different client networks, password retries, OAuth, imports across modes, and concurrent requests across two PostgreSQL-backed web instances. The rejected uploads stop before multipart parsing and generation refusals stop before provider calls. Notes and status polling continue. The worker prunes expired counter rows without waiting on locked PostgreSQL rows.
- The 64-learner capacity rehearsal still completed every synthetic upload on its first attempt, with about 167 ms study-read p95 and 838 ms upload-completion p95 after adding the budget checks.
- Schema version 6 adds the budget table. Validate live proxy address attribution, limits for shared networks, and provider spend under the staging workload before setting launch budgets.

## Provider failover evidence

- Cloudflare's account quota and Voyage's per-credential, endpoint, and model cooldowns are shared across application and worker processes through schema version 6. Cloudflare stays first for retrieval and resumes after the UTC reset. Voyage honors `Retry-After`, and BM25 remains available when both embedding providers are cooling down.
- Synthetic tests covered a web observation reaching an independent ingestion worker, Cloudflare chat quota reports, transient Cloudflare capacity, and overlapping PostgreSQL cooldown writes. `python -m axiom.worker --provider-status` reads shared cooldowns without provider calls or credentials in its output. Live provider response behavior and spend remain staging checks.

## Authentication lifecycle evidence

- Schema version 7 stores hashed browser tokens and short-lived Google sign-in attempts in the shared database. Logout revokes the current token. Password changes rotate the current token and revoke the account's other sessions in the same transaction. The worker clears expired records.
- Synthetic checks exercise copied cookies after logout and password changes, expired browser sessions, isolated PostgreSQL replicas, and concurrent Google callbacks with one provider exchange. The recovery rehearsal rotates the signing key and verifies that a cookie revoked after the backup stays invalid after restore.

## OCR asset download evidence

- PaddleOCR and LlamaParse result assets use credential-free, public-address-pinned HTTPS. Text and figure downloads have byte limits, and figures have a per-job count limit. A deployment can restrict delivery to exact hostnames. Tests cover signed paths, blocked destinations and redirects, size limits, and PaddleOCR text and figures. Real delivery hostnames and response sizes remain staging checks.

## Provider credential storage evidence

- Schema version 8 removes the legacy plaintext Supadata key column. The web process encrypts a learner's replacement key with authenticated encryption bound to their account. The worker uses the same deployment key to read it when processing a YouTube job. Unreadable keys use the existing key-entry and retry flow. The shared environment key pool remains available.
- Synthetic checks cover fresh ciphertext on key replacement, rejection of ciphertext from another account, and worker retrieval through existing YouTube retries. The schema upgrade and shared encryption-key configuration are the deployment checkpoint.

## Upload admission evidence

- The web process caps concurrent multipart uploads and rejects incomplete forms, oversized file parts, and mismatched audio or PDF signatures before source staging. Rejection preserves the previous study source. The audio worker checks file signatures again before sending a recording for transcription.
- Synthetic tests cover malformed and oversized forms, early rejection when upload slots are full, continued note saving, and successful retry after a slot is released.
- With eight upload slots and a synchronized burst of 64 learners, the local PostgreSQL rehearsal returned 224 retryable admission responses. All 64 uploads eventually entered the durable queue and completed on their first worker attempt. The p95 time to enter the queue was about 7.1 seconds under that burst.

## Durable ingestion capacity evidence

- Schema version 9 enforces one active job per study space. Shared job, learner, and input-byte limits are checked before shared storage writes and again in the short enqueue transaction. Replacing an active job reuses its slot. PostgreSQL race coverage verifies that two simultaneous replicas competing for the last slot create one job and retain one staged input.
- Queue reports include active input bytes, and operations checks alert at 90% of shared job or byte capacity. The stale-input sweep batches database reads and keeps scanning past active inputs so they do not consume the removal budget. Tune capacity with the hosted workload.

## Tutor evaluation and usage monitoring evidence

- The authenticated tutor evaluation passes 12 synthetic PDF, text, audio, and YouTube questions and rejects all seven negative controls. CI checks evidence in the prompt, required answer facts, known contradictions, and abstention on missing information using predetermined replies.
- Web and worker logs expose provider call outcomes, latency, reported tokens, and fallback decisions without learner content. `python -m axiom.operations` aggregates activity and checks sustained provider failures, ingestion queue age, and expired job leases. Synthetic tests cover redaction, a cooldown skip, a reranker fallback, token totals, and alert thresholds.
- Staging still needs human review of live model answers on representative sources, billed-usage reconciliation, and a destination and schedule for operational alerts.

## Working agreement

- Work through coherent checkpoints on `axiom-release-readiness`. Group related changes and verify the outcome before committing. The owner authorizes local commits without a separate approval request.
- Use the owner's configured Git name and email for both author and committer. Omit assistant coauthor or contributor attribution.
- Automate implementation and verification within the workspace. Identify concrete manual actions only when external access or owner input is required.
