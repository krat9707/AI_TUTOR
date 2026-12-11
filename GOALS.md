# Axiom project goals

Ship an industry-grade AI tutor with a documented architecture, tested learner workflows, and verifiable release criteria. Use this file for cross-session handoffs and update it when the owner changes direction or a release gate is verified.

## Product scope

- Keep topic study, free-form chat, PDF study, text study, audio study, and YouTube study available. Preserve the learner's ability to reopen their source material, notes, annotations, transcripts, summaries, practice material, and conversation history wherever those features apply.
- The owner authorizes rewrites, architectural changes, improved integrations and mitigations, and new product features. Improve learner-facing behavior when it adds value. Existing backend code, schemas, wire contracts, providers, and prompts can change. Provide migration and regression coverage for affected user data and workflows.
- Replace obsolete implementations and remove temporary adapters after their replacements are verified. Intermediate local builds may break during the rewrite. Keep the release path and any data migration recoverable.

## Engineering priorities

- **FastAPI.** All backend APIs and Google sign-in run natively on FastAPI. Move HTML and static asset delivery off the Flask bridge. Use typed HTTP contracts, async I/O for compatible integrations, bounded execution for synchronous work, and durable jobs for lengthy operations. Remove the Flask bridge, duplicate routes, dependencies, and launchers when their replacements are verified.
- **PostgreSQL.** Use constraints, transactions, row-level locks, and indexes to enforce ownership and consistency and support concurrent workers. Verify schema transitions, import, rollback, and multi-worker behavior against PostgreSQL. Evaluate pgvector with tenant-scoped hybrid retrieval and measure answer quality, latency, and cost before cutover. Keep SQLite available for import and lightweight checks while it is useful.
- **Infrastructure and integrations.** Move uploads and generated assets to private storage usable across replicas. Improve source ingestion, provider failover and quota handling, recovery, and monitoring. Review integrations and mitigations for effectiveness. Prove that they hold as concurrency and data volume grow.
- **Learner experience.** Continue the React and TypeScript workspace with accessible keyboard, touch, and reduced-motion support. Improve tutoring quality, feedback, grounding, and practice as opportunities are validated. Cover both fresh and reopened sessions.

## Release gates

- Exercise the six workflows in a browser and verify that migrated accounts and saved work reopen correctly.
- Verify tenant isolation, authentication and session security, upload handling, egress controls, safe content rendering, and abuse limits.
- Rehearse PostgreSQL and media migration, backup and restore, worker failures and retries, production rollout, and rollback.
- Measure retrieval and tutoring quality, provider costs and reliability, concurrent throughput, tail latency, pool saturation, and queue depth. Record operating targets and production deployment decisions.

## Working agreement

- Work through coherent checkpoints on `axiom-release-readiness`. Group related changes and verify the outcome before committing. The owner authorizes local commits without a separate approval request.
- Use the owner's configured Git name and email for both author and committer. Omit assistant coauthor or contributor attribution.
- Automate implementation and verification within the workspace. Identify concrete manual actions only when external access or owner input is required.
