# Axiom project goals

Ship an industry-grade AI tutor with a documented architecture, tested learner workflows, and verifiable release criteria. Use this file for cross-session handoffs and update it when the owner changes direction or a release gate is verified.

## Product scope

- Keep topic study, free-form chat, PDF study, text study, audio study, and YouTube study available. Preserve the learner's ability to reopen their source material, notes, annotations, transcripts, summaries, practice material, and conversation history wherever those features apply.
- The owner authorizes rewrites, architectural changes, improved integrations and mitigations, and new product features. Improve learner-facing behavior when it adds value. Existing backend code, schemas, wire contracts, providers, and prompts can change. Provide migration and regression coverage for affected user data and workflows.
- Replace obsolete implementations and remove temporary adapters after their replacements are verified. Intermediate local builds may break during the rewrite. Keep the release path and any data migration recoverable.

## Engineering priorities

- **FastAPI.** The web application runs on FastAPI, including APIs, sign-in, HTML and static assets. Continue consolidating typed HTTP contracts, async I/O for compatible integrations, bounded execution for synchronous work, and durable jobs for lengthy operations.
- **PostgreSQL.** Use constraints, transactions, row-level locks, and indexes to enforce ownership and consistency and support concurrent workers. Verify schema transitions, import, rollback, and multi-worker behavior against PostgreSQL. Evaluate pgvector with tenant-scoped hybrid retrieval and measure answer quality, latency, and cost before cutover. Keep SQLite available for import and lightweight checks while it is useful.
- **Infrastructure and integrations.** PDF, text, audio, and YouTube use durable source jobs. Staged inputs, PDF/audio playback files, and OCR figures can use private S3-compatible storage across replicas. Rehearse production bucket cutover and restore, then improve provider failover, distributed quota handling, recovery, and monitoring. Prove that these paths hold as concurrency and data volume grow.
- **Learner experience.** Dashboard runs on React by default. Build the Vite assets before starting FastAPI. The React History preview is available behind `AXIOM_REACT_HISTORY=1`. History opens all six modes, supports keyboard and mobile navigation, and can delete an individual space with confirmation. Carry the React and TypeScript foundation into the public and account screens and the remaining study workspaces. Preserve accessible keyboard, touch, and reduced-motion support. Improve tutoring quality, feedback, grounding, and practice as opportunities are validated. Cover both fresh and reopened sessions.

## Frontend design direction

- Research each workflow before implementing its screen. Check hierarchy, density, and common actions with real content, empty states, and long titles. Keep study materials and active controls in view. [Apple Design Awards](https://developer.apple.com/videos/play/wwdc2019/802/) · [Linear redesign](https://linear.app/now/how-we-redesigned-the-linear-ui) · [Cognitive load](https://www.nngroup.com/articles/minimize-cognitive-load/)
- Dashboard uses warm neutrals, Manrope controls, Instrument Serif display type, and landscape artwork. Reserve illustration for orientation and browsing. Use quieter surfaces for reading and practice. Keep a compact list available for scanning.
- Reuse the EasyUI adaptations in `frontend/src/components/Controls.tsx`, Motion, and Radix menus. Give immediate feedback on press, support cancellation and keyboard input, and respect reduced motion. Use a short reveal for display text and preserve stable reading text. Evaluate lens effects for detailed figures and diagrams. [EasyUI](https://easyui.site/) · [Motion gestures](https://motion.dev/docs/react-gestures) · [Pointer cancellation](https://www.w3.org/WAI/WCAG22/Understanding/pointer-cancellation.html)
- Review desktop and phone layouts in both themes. Check touch targets, keyboard focus after dismissal, repeated actions during pending requests, and interruption during transitions.

## Release gates

- Exercise the six workflows in a browser and verify that migrated accounts and saved work reopen correctly.
- Verify tenant isolation, authentication and session security, upload handling, egress controls, safe content rendering, and abuse limits.
- Rehearse PostgreSQL and media migration, backup and restore, worker failures and retries, production rollout, and rollback.
- Measure retrieval and tutoring quality, provider costs and reliability, concurrent throughput, tail latency, pool saturation, and queue depth. Record operating targets and production deployment decisions.

## Working agreement

- Work through coherent checkpoints on `axiom-release-readiness`. Group related changes and verify the outcome before committing. The owner authorizes local commits without a separate approval request.
- Use the owner's configured Git name and email for both author and committer. Omit assistant coauthor or contributor attribution.
- Automate implementation and verification within the workspace. Identify concrete manual actions only when external access or owner input is required.
