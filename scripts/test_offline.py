"""Run synthetic tests without real provider credentials or external connections."""
import os
import socket
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

for name in (
    "SECRET_KEY", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI",
    "GROQ_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY", "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN",
    "VOYAGE_API_KEY", "PADDLEOCR_ACCESS_TOKEN", "LLAMA_CLOUD_API_KEY", "SUPADATA_KEYS", "AXIOM_CREDENTIAL_KEY", "DATABASE_URL",
    "AXIOM_UPLOAD_DIR", "AXIOM_AVATAR_DIR", "AXIOM_TRUSTED_HOSTS", "AXIOM_S3_BUCKET", "AXIOM_S3_PREFIX", "AXIOM_S3_ENDPOINT_URL",
):
    os.environ[name] = ""
for name in ("AXIOM_LOGIN_NETWORK_BURST", "AXIOM_LOGIN_ACCOUNT_BURST", "AXIOM_SIGNUP_NETWORK_BURST",
             "AXIOM_OAUTH_NETWORK_BURST", "AXIOM_PASSWORD_BURST", "AXIOM_TUTOR_REQUEST_BURST", "AXIOM_SOURCE_REQUEST_BURST"):
    os.environ.pop(name, None)
os.environ["AXIOM_ENV"] = "development"
os.environ.update(DB_POOL_SIZE="5", DB_MAX_OVERFLOW="2", DB_POOL_TIMEOUT="15", AXIOM_TUTOR_CONCURRENCY="8",
                  AXIOM_TUTOR_QUEUE_SIZE="16", AXIOM_TUTOR_QUEUE_WAIT_SECONDS="5", AXIOM_UPLOAD_CONCURRENCY="8",
                  AXIOM_MAX_EMBEDDING_CHUNKS="4096", AXIOM_INGESTION_MAX_JOBS="128", AXIOM_INGESTION_MAX_ACCOUNT_JOBS="4",
                  AXIOM_INGESTION_MAX_BYTES=str(1024 ** 3))


def deny_network(*args, **kwargs):
    raise AssertionError("Network connections disabled for synthetic tests")


socket.socket.connect = deny_network
socket.socket.connect_ex = deny_network
socket.create_connection = deny_network
result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.discover(str(ROOT / "tests")))
raise SystemExit(not result.wasSuccessful())
