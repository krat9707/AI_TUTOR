# Axiom

Axiom is an AI study app that brings course materials, tutoring, and practice questions into one workspace. Students can work through a lecture, ask about something they didn’t understand, and test themselves on the same material.

**Live demo** · _Hosted link coming soon_

## Axiom in action

Say you’re studying for a database exam. Upload your PDF lecture notes, select a paragraph about indexes, and ask the tutor to explain it with an example. Then generate a quiz from the same notes to see what you can answer on your own.

## Features

- **Start with what you have.** Upload a PDF or text file, paste a passage, record or upload audio, or add a YouTube link. You can also start a topic-based study session or open a chat.
- **Study alongside the source.** Read and highlight a PDF next to the tutor, follow a transcript while listening to audio, or jump to a timestamp in a YouTube lesson.
- **Review and practice.** Generate a summary, choose a quiz difficulty, or take a timed exam in the study viewer.
- **Pick up where you left off.** Save your own notes and reopen past sessions from **History**.

## How it works

Axiom uses **Python, Flask, and SQLite** for the backend. Flask renders **Jinja** templates, **JavaScript** handles interactions, and **PDF.js** displays documents in the browser.

1. **Prepare the material.** Axiom extracts text from PDFs, uses OCR for scanned pages when configured, transcribes audio, and fetches YouTube transcripts. [File uploads](axiom/routes/documents.py) · [YouTube transcripts](axiom/routes/youtube.py)
2. **Find relevant passages.** When a student asks about a source, Axiom retrieves relevant excerpts and sends them to the selected model with the question. This is retrieval-augmented generation (RAG). Search uses Cloudflare or Voyage embeddings when available and falls back to BM25 keyword search. [Retrieval](axiom/ai/retrieval.py) · [Tutor prompts](axiom/ai/prompts.yaml)
3. **Save progress.** SQLite stores accounts, sessions, notes, and interactions. Uploaded files and cached indexes are stored on disk so the app can reopen the material later. [Data models](axiom/models.py) · [Session restoration](axiom/handlers.py)

## Run locally

You’ll need Git, Python 3.11 or later, and Poetry.

```sh
git clone https://github.com/krat9707/AI_TUTOR.git
cd AI_TUTOR
poetry install
cp .env.example .env
poetry run python -c "import secrets; print(secrets.token_hex(32))"
```

Uncomment `SECRET_KEY` in `.env` and paste the generated key. Add `GROQ_API_KEY` for the default tutor and audio transcription. You can explore the interface without a model key. The template also lists the settings for YouTube transcripts, PDF OCR, Google sign-in, and other providers. [Environment template](.env.example)

```sh
poetry run flask --app app run
```

Open Axiom in your browser and create an account to reach the dashboard. [Open the local app](http://127.0.0.1:5000)

## Tests

```sh
poetry run python -m unittest discover -s tests
```

### HTTP security configuration

Local development defaults to `AXIOM_ENV=development`. Production must explicitly set `AXIOM_ENV=production`, a strong stable `SECRET_KEY`, comma-separated exact `AXIOM_TRUSTED_HOSTS` and HTTPS ingress. If Google sign-in is enabled, specify the registered trusted HTTPS `GOOGLE_REDIRECT_URI`. State-changing browser API requests use `X-CSRF-Token` from the page's meta tag and the shared `axiomFetch` helper. Reload a page after authentication changes to obtain its new session token. These controls are preliminary; the deployment is not yet production-ready. See `docs/architecture/implementation-checkpoints.md` for verified changes and unresolved release gates.
