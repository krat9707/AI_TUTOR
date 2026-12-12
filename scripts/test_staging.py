"""Run production Axiom against certificate-verified, loopback-only fixtures."""

import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time
import unittest
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from axiom.database import Database
from scripts.postgres_fixture import temporary_postgres


@contextmanager
def web_server(socket_fd, origin, environment, cert, key, client):
    command = [sys.executable, "-m", "uvicorn", "axiom.asgi:create_asgi_app", "--factory", "--fd", str(socket_fd),
               "--ssl-certfile", cert, "--ssl-keyfile", key, "--no-access-log", "--no-proxy-headers"]
    with subprocess.Popen(command, cwd=ROOT, env=environment, pass_fds=(socket_fd,)) as server:
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and server.poll() is None:
                try:
                    response = client.get(origin.join("/health/live"), timeout=0.5)
                except (httpx.ConnectError, httpx.TimeoutException):
                    time.sleep(0.05)
                    continue
                if response.status_code == 200:
                    break
                raise RuntimeError(f"Staging fixture health returned HTTP {response.status_code}")
            else:
                raise RuntimeError("Staging fixture web server failed to start")
            yield
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


class StagingTest(unittest.TestCase):
    def test_production_https_and_database_tls(self):
        environment = {"PATH": os.environ["PATH"], "LC_ALL": "C", "PYTHON_DOTENV_DISABLED": "1"}
        self.enterContext(patch.dict(os.environ, environment, clear=True))
        files = Path(self.enterContext(TemporaryDirectory(prefix="axiom-staging-"))).resolve()
        cert, key = files / "server.crt", files / "server.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
                        "-out", cert, "-keyout", key], check=True, capture_output=True)
        key.chmod(0o600)
        _, database_url = self.enterContext(temporary_postgres(tls=(cert, key)))
        wrong_name = database_url.set(host="other.invalid").update_query_dict({"hostaddr": "127.0.0.1"})
        with closing(Database(wrong_name)) as database:
            with self.assertRaisesRegex(OperationalError, "does not match host name"):
                database.engine.connect()

        listener = self.enterContext(closing(socket.socket()))
        listener.bind(("127.0.0.1", 0))
        host, port = listener.getsockname()
        origin = httpx.URL(f"https://{host}:{port}")
        environment = {
            **os.environ, "AXIOM_ENV": "production", "SECRET_KEY": secrets.token_urlsafe(48),
            "DATABASE_URL": database_url.render_as_string(hide_password=False), "AXIOM_TRUSTED_HOSTS": origin.netloc.decode(),
            "AXIOM_UPLOAD_DIR": str(files / "uploads"), "AXIOM_AVATAR_DIR": str(files / "avatars"),
            "GOOGLE_CLIENT_ID": "fixture", "GOOGLE_CLIENT_SECRET": "fixture",
            "GOOGLE_REDIRECT_URI": str(origin.join("/auth/google/callback")),
        }
        subprocess.run([sys.executable, "-m", "axiom.migrations", "upgrade"], cwd=ROOT, env=environment, check=True)
        context = ssl.create_default_context(cafile=cert)
        with httpx.Client(verify=context, trust_env=False) as client:
            with web_server(listener.fileno(), origin, environment, cert, key, client):
                with self.assertRaises(httpx.ConnectError):
                    httpx.get(origin.join("/health/live"), trust_env=False, timeout=2)
                subprocess.run([sys.executable, ROOT / "scripts" / "verify_staging.py", str(origin),
                                "--ca-file", cert, "--google"], cwd=ROOT, env=environment, check=True)
                self.assertEqual(client.get(origin.join("/login"), headers={"Host": "other.invalid"}).status_code, 400)
                headers = self.csrf_headers(client.get(origin.join("/register")))
                created = client.post(origin.join("/api/auth/register"), headers=headers,
                                      json={"username": "fixture", "email": "fixture@example.test", "password": "fixture-password"})
                self.assertEqual(created.status_code, 200, created.text)
                headers = self.csrf_headers(client.get(origin.join("/profile")))
                avatar = bytes.fromhex("89504e470d0a1a0a") + b"fixture"
                uploaded = client.post(origin.join("/api/auth/upload_avatar"), headers=headers,
                                       files={"avatar": ("fixture.png", avatar, "image/png")})
                self.assertEqual(uploaded.status_code, 200, uploaded.text)
                avatar_url = origin.join("/static/" + uploaded.json()["avatar_url"])

        with httpx.Client(verify=context, trust_env=False) as client:
            with web_server(listener.fileno(), origin, environment, cert, key, client):
                fetched = client.get(avatar_url)
                self.assertEqual((fetched.status_code, fetched.content), (200, avatar))
                self.assertEqual(client.get(origin.join("/health/ready")).json(), {"status": "ready"})

    def csrf_headers(self, response):
        self.assertEqual(response.status_code, 200)
        token = re.search(r'<meta name="csrf-token" content="([^"]+)"', response.text)
        self.assertIsNotNone(token)
        return {"X-CSRF-Token": token[1]}


if __name__ == "__main__":
    unittest.main(verbosity=2)
