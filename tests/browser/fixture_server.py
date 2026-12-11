"""Serve the real Axiom app and worker with disposable browser-test data."""

import logging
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

from flask import send_file
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from werkzeug.serving import make_server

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
    buffer.seek(0)
    return send_file(buffer, mimetype="application/pdf")


def deny_network(*args, **kwargs):
    raise AssertionError("Browser fixtures cannot make outbound connections")


def serve(app):
    if os.getenv("AXIOM_BROWSER_ASGI") == "1":
        import uvicorn

        from axiom.asgi import asgi_from_flask

        uvicorn.run(asgi_from_flask(app), host="127.0.0.1", port=5057,
                    lifespan="on", ws="none", log_level="warning")
    else:
        with make_server("127.0.0.1", 5057, app, threaded=True) as server:
            server.serve_forever()


def main():
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix="axiom-browser-")))
        stack.enter_context(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}))
        stack.enter_context(patch.object(socket.socket, "connect", deny_network))
        stack.enter_context(patch.object(socket.socket, "connect_ex", deny_network))
        stack.enter_context(patch("axiom.ai.retrieval.embedding_models", return_value={}))
        stack.enter_context(patch("axiom.services.document_ingestion.ocr_pdf", return_value=None))
        stack.enter_context(patch("axiom.services.media_sources.transcribe_audio",
                                  return_value="Sound waves travel through a medium."))
        stack.enter_context(patch("axiom.services.youtube._fetch_yt_transcript", return_value=(
            {"content": [{"text": "An equation balances both sides.", "offset": 2400}]}, "pool",
        )))
        stack.enter_context(patch("axiom.services.youtube._fetch_title", return_value="Fixture lecture"))
        stack.enter_context(patch("axiom.ai.assistant.StudyAssistantHandler.summarize_content",
                                  return_value="## Main idea\n\nKeep both sides **equal**."))
        uploads = str(root / "uploads")
        app = create_app({
            "TESTING": True, "AXIOM_ENV": "test", "SECRET_KEY": secrets.token_hex(32),
            "AXIOM_TRUSTED_HOSTS": ("127.0.0.1:5057",), "UPLOAD_FOLDER": uploads,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{root / 'fixture.db'}",
        })
        app.add_url_rule("/_fixtures/lecture.pdf", view_func=fixture_pdf)
        web_database = app.extensions["axiom_database"]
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
            serve(app)
        finally:
            stop.set()
            worker.join(timeout=10)


if __name__ == "__main__":
    main()
