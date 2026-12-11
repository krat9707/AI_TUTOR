"""Serve the real Axiom app and worker with disposable browser-test data."""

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
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from axiom import create_app
from axiom.database import Database
from axiom.worker import process_once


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


def deny_network(*args, **kwargs):
    raise AssertionError("Browser fixtures cannot make outbound connections")


def fixture_transcript(video_id, personal_key):
    if video_id == "fixtureYT02" and not personal_key:
        raise RuntimeError("QUOTA_EXHAUSTED")
    return {"content": [{"text": "An equation balances both sides.", "offset": 2400}]}, (
        "user" if personal_key else "pool"
    )


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="axiom-browser-")))
        stack.enter_context(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}))
        stack.enter_context(patch.object(socket.socket, "connect", deny_network))
        stack.enter_context(patch.object(socket.socket, "connect_ex", deny_network))
        stack.enter_context(patch("axiom.ai.retrieval.embedding_models", return_value={}))
        stack.enter_context(patch("axiom.services.document_ingestion.ocr_pdf", return_value=None))
        stack.enter_context(patch("axiom.services.audio_ingestion.transcribe_audio",
                                  return_value="Sound waves travel through a medium."))
        stack.enter_context(patch("axiom.services.youtube._fetch_yt_transcript", side_effect=fixture_transcript))
        stack.enter_context(patch("axiom.services.youtube._fetch_title", return_value="Fixture lecture"))
        stack.enter_context(patch("axiom.ai.assistant.StudyAssistantHandler.summarize_content",
                                  return_value="## Main idea\n\nKeep both sides **equal**."))
        uploads = str(root / "uploads")
        app = create_app({
            "TESTING": True, "AXIOM_ENV": "test", "SECRET_KEY": secrets.token_hex(32),
            "AXIOM_TRUSTED_HOSTS": ("127.0.0.1:5057",), "UPLOAD_FOLDER": uploads,
            "DATABASE_URL": f"sqlite:///{root / 'fixture.db'}",
        })
        app.add_api_route("/_fixtures/lecture.pdf", fixture_pdf)
        web_database = app.state.database
        stack.callback(web_database.close)
        worker_database = Database(web_database.engine.url)
        stack.callback(worker_database.close)

        stop = threading.Event()

        def work():
            while not stop.wait(0.05):
                process_once(worker_database, uploads)

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        try:
            uvicorn.run(app, host="127.0.0.1", port=5057, lifespan="on", ws="none", log_level="warning")
        finally:
            stop.set()
            worker.join(timeout=10)


if __name__ == "__main__":
    main()
