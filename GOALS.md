# Axiom project goals

Ship an industry-grade AI tutor with a documented architecture, tested learner workflows, and verifiable release criteria. Use this file for cross-session handoffs and update it when the owner changes direction or a release gate is verified.

## Product scope

- Keep topic study, free-form chat, PDF study, text study, audio study, and YouTube study available. Preserve the learner's ability to reopen their source material, notes, annotations, transcripts, summaries, practice material, and conversation history wherever those features apply.
- For backend services, AI, data storage, and integrations, the owner authorizes independent rewrites and architectural improvements that preserve the intended results. Schemas, wire contracts, providers, and prompts can change. Provide migration and regression coverage for affected user data and workflows.
- Replace obsolete implementations and remove temporary adapters after their replacements are verified. Intermediate local builds may break during the rewrite. Keep the release path and any data migration recoverable.

## Engineering priorities

- **FastAPI.** The web application runs on FastAPI, including APIs, sign-in, HTML and static assets. Continue consolidating typed HTTP contracts, async I/O for compatible integrations, bounded execution for synchronous work, and durable jobs for lengthy operations.
- **PostgreSQL.** Use constraints, transactions, row-level locks, and indexes to enforce ownership and consistency and support concurrent workers. Verify schema transitions, import, rollback, and multi-worker behavior against PostgreSQL. Evaluate pgvector with tenant-scoped hybrid retrieval and measure answer quality, latency, and cost before cutover. Keep SQLite available for import and lightweight checks while it is useful.
- **Infrastructure and integrations.** PDF, text, audio, and YouTube use durable source jobs. Staged inputs, PDF/audio playback files, and OCR figures can use private S3-compatible storage across replicas. Rehearse production bucket cutover and restore, then improve provider failover, distributed quota handling, recovery, and monitoring. Prove that these paths hold as concurrency and data volume grow.
- **Learner experience.** Dashboard runs on React by default. Build the Vite assets before starting FastAPI. The React History preview is available behind `AXIOM_REACT_HISTORY=1`. History opens all six modes, supports keyboard and mobile navigation, and can delete an individual space with confirmation. Sign-in, registration, and Profile run on React and TypeScript. Landing and About render on the server, with TypeScript handling Landing interactions. Standalone chat uses React and TypeScript with the current chat and quiz layout. Topic and YouTube share a React workspace for tutoring, notes, summaries, practice, timed exams, and YouTube source tools. Text and Audio share a React reader with selection tools, chapters, highlights, and mode-specific playback. Highlights are available when reopening a session in the same browser tab. PDF study runs on React with a locally bundled PDF.js viewer, OCR and figures, saved highlights and chat, and the shared study tools. The next frontend checkpoint is the cutover rehearsal across all six study modes, including the History rollout and saved-work parity. Preserve accessible keyboard, touch, and reduced-motion support. Improve tutoring quality, feedback, grounding, and practice as opportunities are validated. Cover both fresh and reopened sessions.

## UI implementation agreement

- Leave the current Dashboard as it stands. For each future UI migration, use that screen’s existing appearance, layout, controls, interactions, and behavior as the baseline. Only change the design or add UI features when the owner explicitly requests them. This supersedes earlier redesign and animation plans.
- Rewrite the existing UI logic in clean, maintainable React and TypeScript. Keep rendering, state, and API calls easy to change independently. Share components where behavior genuinely overlaps.
- Verify parity against the original screen on desktop and mobile, including keyboard and touch interactions, error states, and reopening saved work. These UI constraints apply only to frontend work.

## Release gates

- Exercise the six workflows in a browser and verify that migrated accounts and saved work reopen correctly.
- Verify tenant isolation, authentication and session security, upload handling, egress controls, safe content rendering, and abuse limits.
- Rehearse PostgreSQL and media migration, backup and restore, worker failures and retries, production rollout, and rollback.
- Measure retrieval and tutoring quality, provider costs and reliability, concurrent throughput, tail latency, pool saturation, and queue depth. Record operating targets and production deployment decisions.

## Working agreement

- Work through coherent checkpoints on `axiom-release-readiness`. Group related changes and verify the outcome before committing. The owner authorizes local commits without a separate approval request.
- Use the owner's configured Git name and email for both author and committer. Omit assistant coauthor or contributor attribution.
- Automate implementation and verification within the workspace. Identify concrete manual actions only when external access or owner input is required.
