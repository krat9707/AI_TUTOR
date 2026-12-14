"""Run production Axiom against certificate-verified, loopback-only fixtures."""

import json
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
from urllib.parse import parse_qs, urlsplit

import httpx
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from axiom.database import Database
from axiom.models import StudySession, User
from scripts.media_fixture import wav_fixture
from scripts.postgres_fixture import temporary_postgres


@contextmanager
def running_process(command, environment, **options):
    with subprocess.Popen(command, cwd=ROOT, env=environment, **options) as process:
        try:
            yield process
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@contextmanager
def web_server(socket_fd, origin, environment, cert, key, client):
    command = [sys.executable, "-c", _WEB, str(socket_fd), cert, key]
    with running_process(command, environment, pass_fds=(socket_fd,)) as server:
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


def create_sources(files):
    pdf = files / "lesson.pdf"
    writer = PdfWriter()
    page = writer.add_blank_page(400, 400)
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({
        NameObject("/F1"): DictionaryObject({NameObject("/Type"): NameObject("/Font"),
                                           NameObject("/Subtype"): NameObject("/Type1"),
                                           NameObject("/BaseFont"): NameObject("/Helvetica")}),
    })})
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 20 Tf 44 300 Td (Add fractions with a common denominator.) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    writer.write(pdf)
    audio = files / "lesson.wav"
    audio.write_bytes(wav_fixture(frames=800))
    return pdf, audio


_WORKER = """
from unittest.mock import patch
from axiom.worker import main

with (
    patch('axiom.services.audio_ingestion.transcribe_audio', return_value='A synthetic recording about fractions.'),
    patch('axiom.services.youtube._fetch_yt_transcript',
          return_value=({'content': [{'offset': 2400, 'text': 'Use a common denominator.'}]}, 'pool')),
    patch('axiom.services.youtube._fetch_title', return_value='Fixture lesson'),
):
    main()
"""


_WEB = """
import base64
import hashlib
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

import requests
import uvicorn


def exchange(url, *, data, timeout, allow_redirects):
    assert url == 'https://oauth2.googleapis.com/token'
    assert data['client_id'] == os.environ['GOOGLE_CLIENT_ID']
    assert data['client_secret'] == os.environ['GOOGLE_CLIENT_SECRET']
    assert data['redirect_uri'] == os.environ['GOOGLE_REDIRECT_URI']
    assert data['grant_type'] == 'authorization_code'
    assert not allow_redirects
    verifier = data['code_verifier'].encode('ascii')
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b'=').decode('ascii')
    assert data['code'] == challenge
    return SimpleNamespace(status_code=200, json=lambda: {'access_token': 'fixture-google-token'})


def profile(url, *, headers, timeout, allow_redirects):
    assert url == 'https://www.googleapis.com/oauth2/v3/userinfo'
    assert headers == {'Authorization': 'Bearer fixture-google-token'}
    assert not allow_redirects
    return SimpleNamespace(status_code=200, json=lambda: {
        'sub': 'staging-google-subject', 'email': 'google-learner@example.test',
        'email_verified': True, 'name': 'Staging Google Learner',
    })


provider = SimpleNamespace(post=exchange, get=profile, RequestException=requests.RequestException)
with patch('axiom.services.google_login.requests', provider):
    uvicorn.run('axiom.asgi:create_asgi_app', factory=True, fd=int(sys.argv[1]),
                ssl_certfile=sys.argv[2], ssl_keyfile=sys.argv[3], access_log=False, proxy_headers=False)
"""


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
        google = self.enterContext(httpx.Client(verify=context, trust_env=False))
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

                with httpx.Client(verify=context, trust_env=False) as observer:
                    headers = self.csrf_headers(observer.get(origin.join("/register")))
                    created = observer.post(origin.join("/api/auth/register"), headers=headers,
                                            json={"username": "observer", "email": "observer@example.test", "password": "other-password"})
                    self.assertEqual(created.status_code, 200)
                pdf, audio = create_sources(files)
                study_env = {**environment, "AXIOM_STAGING_OWNER_LOGIN": "fixture", "AXIOM_STAGING_OWNER_PASSWORD": "fixture-password",
                             "AXIOM_STAGING_OBSERVER_LOGIN": "observer", "AXIOM_STAGING_OBSERVER_PASSWORD": "other-password"}
                study_check = [sys.executable, ROOT / "scripts" / "verify_staging_study.py", str(origin), "--ca-file", cert, "--pdf", pdf]
                with running_process([sys.executable, "-c", _WORKER], environment):
                    result = subprocess.run([*study_check, "--audio", audio, "--youtube", "https://youtu.be/Rl0ludWTLxs", "--timeout", "30"],
                                            cwd=ROOT, env=study_env, check=True, stdout=subprocess.PIPE, text=True)
                report = json.loads(result.stdout)
                self.assertEqual(report["sources_imported"], ["pdf", "text", "audio", "youtube"])
                self.assertEqual(report["workspaces_reopened"], ["topic", "chat", "pdf", "text", "audio", "youtube"])
                stalled = subprocess.run([*study_check, "--timeout", "1"], cwd=ROOT, env=study_env, capture_output=True, text=True)
                self.assertEqual(stalled.returncode, 1)
                self.assertIn("Timed out waiting for", stalled.stderr)
                with closing(Database(database_url)) as database, database.session() as session:
                    self.assertEqual(session.scalar(select(func.count()).select_from(StudySession)), 0)

                google_start = google.get(origin.join("/auth/google"))
                self.assertEqual(google_start.status_code, 302)
                oauth = parse_qs(urlsplit(google_start.headers["Location"]).query)
                callback = {"state": oauth["state"][0], "code": oauth["code_challenge"][0]}
                attempt_cookie = google.cookies["session"]

        with httpx.Client(verify=context, trust_env=False) as client:
            with web_server(listener.fileno(), origin, environment, cert, key, client):
                fetched = client.get(avatar_url)
                self.assertEqual((fetched.status_code, fetched.content), (200, avatar))
                self.assertEqual(client.get(origin.join("/health/ready")).json(), {"status": "ready"})
                callback_url = origin.join("/auth/google/callback")
                signed_in = google.get(callback_url, params=callback)
                self.assertEqual((signed_in.status_code, signed_in.headers["Location"]), (302, "/dashboard"))
                self.assertEqual(google.get(origin.join("/api/user/stats")).status_code, 200)
                replay = client.get(callback_url, params=callback, headers={"Cookie": f"session={attempt_cookie}"})
                self.assertEqual((replay.status_code, replay.headers["Location"]), (302, "/login"))
                self.assertEqual(client.get(origin.join("/api/user/stats")).status_code, 401)
                with closing(Database(database_url)) as database, database.session() as session:
                    identity = session.scalar(select(User.email).where(User.google_id == "staging-google-subject"))
                    self.assertEqual(identity, "google-learner@example.test")

    def csrf_headers(self, response):
        self.assertEqual(response.status_code, 200)
        token = re.search(r'<meta name="csrf-token" content="([^"]+)"', response.text)
        self.assertIsNotNone(token)
        return {"X-CSRF-Token": token[1]}


if __name__ == "__main__":
    unittest.main(verbosity=2)
