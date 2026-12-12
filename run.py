#!/usr/bin/env python3
"""Launch Axiom and its ingestion worker for local development."""
import os
import signal
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv


def main():
    load_dotenv()
    if os.getenv("AXIOM_ENV", "development").lower() == "production":
        raise RuntimeError("Do not use the development launcher in production")
    import uvicorn

    port = int(os.getenv("PORT", "5000"))
    worker = subprocess.Popen([sys.executable, "-m", "axiom.worker"], cwd=Path(__file__).resolve().parent,
                              stdin=subprocess.DEVNULL, start_new_session=os.name == "posix")
    try:
        uvicorn.run("axiom.asgi:create_asgi_app", factory=True, host="127.0.0.1", port=port)
    finally:
        if worker.poll() is None:
            worker.send_signal(signal.SIGINT if os.name == "posix" else signal.SIGTERM)
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()


if __name__ == "__main__":
    main()
