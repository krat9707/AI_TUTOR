"""Serve the real Axiom app and worker with disposable browser-test data."""

import json
import os
import secrets
import signal
import socket
import sys
import threading
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.responses import Response
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from starlette.routing import Mount
from starlette.staticfiles import StaticFiles
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from axiom import create_app
from axiom.database import Database
from axiom.storage import make_storage
from axiom.worker import process_once
from scripts.postgres_fixture import temporary_postgres


def fixture_pdf():
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for label, rotation in (("Fixture first page", 0), ("Fixture rotated page", 90)):
        page = writer.add_blank_page(400, 460)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        content = DecodedStreamObject()
        content.set_data(f"BT /F1 20 Tf 44 386 Td ({label}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(content)
        page.rotate(rotation)
    buffer = BytesIO()
    writer.write(buffer)
    return Response(buffer.getvalue(), media_type="application/pdf")


def fixture_scanned_pdf():
    writer = PdfWriter()
    writer.add_blank_page(400, 460)
    writer.add_metadata({"/Title": "Scanned fixture"})
    buffer = BytesIO()
    writer.write(buffer)
    return Response(buffer.getvalue(), media_type="application/pdf")


def fixture_ocr(path):
    try:
        if PdfReader(path).metadata.title != "Scanned fixture":
            return None
    except (AttributeError, OSError, PdfReadError, ValueError):
        return None
    lines = [
        "# Scanned equation",
        "Legacy scan content.",
        "First Repeat phrase belongs here.",
        "Second Repeat **phrase** belongs here.",
        *[f"Work through scan exercise {index} before checking your solution." for index in range(12)],
        "Check the solution by substituting the value into the original equation.",
    ]
    pixel = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGOosXoLAALZAaQGKdQKAAAAAElFTkSuQmCC"
    return {"pages": [{
        "index": 0, "markdown": "\n\n".join(lines),
        "images": [{"image_base64": pixel}],
    }]}


def deny_network(*args, **kwargs):
    raise AssertionError("Browser fixtures cannot make outbound connections")


def fixture_transcript(video_id, personal_key):
    if video_id == "fixtureYT02" and not personal_key:
        raise RuntimeError("QUOTA_EXHAUSTED")
    return {"content": [
        {"text": "An equation balances both sides.", "offset": 2400},
        {"text": "Perform the same operation on each side.", "offset": 9000},
        {"text": "Isolate the variable.", "offset": 32000},
    ]}, (
        "user" if personal_key else "pool"
    )


def fixture_tutor_prompt(prompt):
    if "Identify the key concepts" in prompt:
        return json.dumps(["Inverse operations", "Equivalent equations"])
    if "Explain Inverse operations to a" in prompt:
        explanation = {
            "explanation": "## Definition\n\nUse the **same operation** on both sides.",
            "example": ["Subtract 3 from both sides of x + 3 = 7."],
            "key_takeaway": "Keep the equation balanced.",
        }
        return "```json\n" + json.dumps(explanation) + "\n```"
    if "Divide the text into sections" in prompt:
        return json.dumps([{"title": "Check the solution", "summary": "Substitute into the original equation.",
                            "start_snippet": "Check the solution by substituting the value"}])
    return "Apply the **same operation** to both sides."


def fixture_storage(stack):
    if os.getenv("AXIOM_BROWSER_S3") != "1":
        return {}
    import boto3
    from moto import mock_aws

    stack.enter_context(mock_aws())
    session = boto3.Session(aws_access_key_id="fixture", aws_secret_access_key="fixture", region_name="us-east-1")
    client = session.client("s3")
    stack.callback(client.close)
    client.create_bucket(Bucket="axiom-browser-fixture")
    stack.enter_context(patch("boto3.client", side_effect=session.client))
    return {"AXIOM_S3_BUCKET": "axiom-browser-fixture", "AXIOM_S3_PREFIX": "browser", "AXIOM_S3_ENDPOINT_URL": ""}


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="axiom-browser-")))
        stack.enter_context(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1", "AXIOM_S3_BUCKET": "",
                                                   "GROQ_API_KEY": "fixture-only"}))
        database_url = f"sqlite:///{root / 'fixture.db'}"
        if os.getenv("AXIOM_BROWSER_POSTGRES") == "1":
            _, url = stack.enter_context(temporary_postgres())
            database_url = str(url)
        stack.enter_context(patch.object(socket.socket, "connect", deny_network))
        stack.enter_context(patch.object(socket.socket, "connect_ex", deny_network))
        stack.enter_context(patch("axiom.ai.retrieval.embedding_models", return_value={}))
        stack.enter_context(patch("axiom.services.document_ingestion.ocr_pdf", side_effect=fixture_ocr))
        stack.enter_context(patch("axiom.services.audio_ingestion.transcribe_audio",
                                  return_value="Sound waves travel through a medium."))
        stack.enter_context(patch("axiom.services.youtube._fetch_yt_transcript", side_effect=fixture_transcript))
        stack.enter_context(patch("axiom.services.youtube._fetch_title", return_value="Fixture lecture"))
        stack.enter_context(patch("axiom.ai.assistant.StudyAssistantHandler.summarize_content",
                                  return_value="## Main idea\n\nKeep both sides **equal**."))
        stack.enter_context(patch("axiom.ai.assistant.StudyAssistantHandler.get_tutoring",
                                  return_value="Use **inverse operations**."))
        stack.enter_context(patch("axiom.ai.assistant.StudyAssistantHandler.run_tutor_prompt",
                                  side_effect=fixture_tutor_prompt))
        stack.enter_context(patch("axiom.ai.assistant.StudyAssistantHandler.generate_quiz",
                                  return_value=json.dumps([
                                      {"question": "Which operation undoes addition?",
                                       "options": ["Subtraction", "Multiplication"], "answer": 0,
                                       "explanation": "They are inverse operations."},
                                      {"question": "What is 2 + 2?", "options": ["3", "4"],
                                       "correct_answer": "B.", "explanation": "Two pairs make four."},
                                  ])))
        uploads = str(root / "uploads")
        avatars = root / "avatars"
        avatars.mkdir()
        storage_config = fixture_storage(stack)
        app = create_app({
            "TESTING": True, "AXIOM_ENV": "test", "SECRET_KEY": secrets.token_hex(32),
            "AXIOM_TRUSTED_HOSTS": ("127.0.0.1:5057",), "UPLOAD_FOLDER": uploads,
            "DATABASE_URL": database_url,
            "AVATAR_FOLDER": str(avatars),
            **storage_config,
        })
        app.router.routes.insert(0, Mount("/static/avatars", app=StaticFiles(directory=avatars)))
        app.add_api_route("/_fixtures/lecture.pdf", fixture_pdf)
        app.add_api_route("/_fixtures/scanned.pdf", fixture_scanned_pdf)
        web_database = app.state.database
        stack.callback(web_database.close)
        worker_database = Database(web_database.engine.url)
        stack.callback(worker_database.close)
        worker_uploads = str(root / "worker-cache") if storage_config else uploads
        Path(worker_uploads).mkdir(exist_ok=True)
        worker_storage = make_storage(worker_uploads, app.state.config)
        stack.callback(worker_storage.close)

        stop = threading.Event()

        def work():
            while not stop.wait(0.05):
                process_once(worker_database, worker_uploads, storage=worker_storage)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        try:
            uvicorn.run(app, host="127.0.0.1", port=5057, lifespan="on", ws="none", log_level="warning")
        finally:
            stop.set()
            worker.join(timeout=10)


if __name__ == "__main__":
    main()
