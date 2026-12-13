"""Exercise authenticated Axiom study routes and the deployed ingestion worker."""

import argparse
import json
import os
import re
import ssl
import sys
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx

if __package__:
    from .verify_staging import CheckFailed, origin_url, require
else:
    from verify_staging import CheckFailed, origin_url, require


MODES = ("topic", "chat", "pdf", "text", "audio", "youtube")
CSRF = re.compile(r'<meta name="csrf-token" content="([^"<>]+)"')


def check_status(response, status):
    require(response.status_code == status,
            f"{response.request.method} {response.request.url.path} returned HTTP {response.status_code}, expected {status}")
    return response


def json_response(response, status=200):
    check_status(response, status)
    try:
        payload = response.json()
    except ValueError:
        raise CheckFailed(f"Expected JSON from {response.request.url.path}") from None
    require(isinstance(payload, dict), f"Expected a JSON object from {response.request.url.path}")
    return payload


def identifier(payload, name):
    value = payload.get(name)
    try:
        require(isinstance(value, str) and str(UUID(value)) == value, f"Invalid {name} in staging response")
    except ValueError:
        raise CheckFailed(f"Invalid {name} in staging response") from None
    return value


def sign_in(client, credentials):
    client.cookies.clear()
    login = check_status(client.get("/login"), 200)
    token = CSRF.search(login.text)
    require(token, "Missing CSRF token on the login page")
    headers = {"X-CSRF-Token": token[1]}
    require(json_response(client.post("/api/auth/login", json=credentials, headers=headers)).get("ok"),
            "The staging sign-in failed")
    dashboard = check_status(client.get("/dashboard"), 200)
    token = CSRF.search(dashboard.text)
    require(token, "Missing CSRF token after sign-in")
    return {"X-CSRF-Token": token[1]}


def submit_file(client, path, file, headers, *, audio=False):
    if audio:
        endpoint, field, name = "upload_audio", "audio", "staging" + file.suffix.lower()
    else:
        endpoint, field, name = "upload_doc", "file", "staging.pdf" if file else "staging.txt"
    headers = {**headers, "Prefer": "respond-async"}
    url = f"{path}/{endpoint}"
    if file:
        with file.open("rb") as source:
            response = client.post(url, headers=headers, files={field: (name, source)})
    else:
        response = client.post(url, headers=headers, files={field: (name, b"Synthetic staging text about fractions.")})
    return identifier(json_response(response, 202), "job_id")


def await_jobs(client, pending, timeout):
    deadline = monotonic() + timeout
    waiting = dict(pending)
    while waiting:
        for mode, path in list(waiting.items()):
            require(monotonic() < deadline, f"Timed out waiting for {', '.join(waiting)} ingestion")
            state = json_response(client.get(path, timeout=min(10, max(0.1, deadline - monotonic())))).get("status")
            if state == "succeeded":
                del waiting[mode]
            else:
                require(state in ("queued", "running"), f"The {mode} worker job did not succeed")
        if waiting:
            sleep(min(1, max(0, deadline - monotonic())))


def check_media(owner, observer, mode, sid, data, file):
    name = data.get("pdf_filename")
    require(isinstance(name, str) and name.startswith(sid + "_"), f"Missing published {mode} filename")
    url = f"/api/session/{sid}/{mode}/{quote(name[len(sid) + 1:], safe='')}"
    size = file.stat().st_size
    end = min(size, 8) - 1
    with file.open("rb") as source:
        expected = source.read(8)
    head = check_status(owner.head(url), 200)
    require(head.headers.get("Content-Length") == str(size), f"Published {mode} size differs from the fixture")
    headers = {"Range": f"bytes=0-{end}"}
    with owner.stream("GET", url, headers=headers) as response:
        check_status(response, 206)
        require(response.headers.get("Content-Range") == f"bytes 0-{end}/{size}", f"Incorrect {mode} byte range")
        require(next(response.iter_raw(chunk_size=end + 1), b"") == expected, f"Incorrect {mode} bytes")
    check_status(observer.get(url, headers=headers), 404)


def check_study(owner, observer, credentials, other_credentials, *, pdf, audio=None, youtube=None, timeout=300):
    require(credentials["identifier"].strip().lower() != other_credentials["identifier"].strip().lower(),
            "Use two different staging test accounts")
    headers = sign_in(owner, credentials)
    sign_in(observer, other_credentials)
    sessions, pending = {}, {}
    label = f"Staging rehearsal {uuid4().hex[:12]}"
    started = monotonic()
    cleanup_failures = []
    try:
        for mode in MODES:
            created = owner.post("/api/session/create", headers=headers, json={"topic": f"{label} {mode}", "content_type": mode})
            sid = sessions[mode] = identifier(json_response(created), "sid")
            check_status(observer.get(f"/api/session/{sid}/data"), 404)
            if mode != "chat":
                json_response(owner.post(f"/api/session/{sid}/save_notes", headers=headers, json={"notes": label}))

        files = {"pdf": pdf, "text": None}
        if audio:
            files["audio"] = audio
        for mode, file in files.items():
            path = f"/api/session/{sessions[mode]}"
            job = submit_file(owner, path, file, headers, audio=mode == "audio")
            pending[mode] = f"{path}/ingestion/{job}"
        if youtube:
            path = f"/api/session/{sessions['youtube']}"
            job = identifier(json_response(owner.post(f"{path}/add_youtube", json={"url": youtube}, headers=headers), 202), "job_id")
            pending["youtube"] = f"{path}/ingestion/{job}"
        for path in pending.values():
            check_status(observer.get(path), 404)
        await_jobs(owner, pending, timeout)

        cleanup_cookies = httpx.Cookies(owner.cookies)
        try:
            headers = sign_in(owner, credentials)
        except (CheckFailed, httpx.RequestError):
            owner.cookies = cleanup_cookies
            raise
        history = check_status(owner.get("/history"), 200)
        for mode, sid in sessions.items():
            path = f"/api/session/{sid}"
            require(sid in history.text, f"The new {mode} space is absent from History")
            check_status(owner.get(f"/{'chat' if mode == 'chat' else 'session'}/{sid}"), 200)
            data = json_response(owner.get(f"{path}/data"))
            require(data.get("content_type") == mode, f"Unexpected saved mode for the {mode} space")
            if mode != "chat":
                require(data.get("notes") == label, f"Saved notes did not reopen in the {mode} space")
            if mode in pending:
                require(isinstance(data.get("doc_count"), int) and data["doc_count"] > 0, f"Missing extracted {mode} source")
            if mode in ("pdf", "audio") and files.get(mode):
                check_media(owner, observer, mode, sid, data, files[mode])
            if mode == "youtube" and youtube:
                transcript = json_response(owner.get(f"{path}/transcript"))
                require(transcript.get("chunks"), "The imported YouTube transcript did not reopen")
    finally:
        for sid in sessions.values():
            try:
                if owner.delete(f"/api/session/{sid}/delete", headers=headers).status_code not in (200, 404):
                    cleanup_failures.append(sid)
            except httpx.RequestError:
                cleanup_failures.append(sid)
        if cleanup_failures:
            print("Staging cleanup failed for: " + ", ".join(cleanup_failures), file=sys.stderr)

    require(not cleanup_failures, "Some rehearsal spaces could not be removed")
    return {"workspaces_reopened": list(sessions), "sources_imported": list(pending),
            "seconds": round(monotonic() - started, 2)}


def staging_credentials(prefix):
    credentials = {"identifier": os.getenv(f"{prefix}_LOGIN"), "password": os.getenv(f"{prefix}_PASSWORD")}
    require(all(credentials.values()), f"Supply {prefix}_LOGIN and {prefix}_PASSWORD in the environment")
    return credentials


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Staging HTTPS origin")
    parser.add_argument("--pdf", type=Path, required=True, help="Small synthetic PDF with extractable text")
    parser.add_argument("--audio", type=Path, help="Optional small synthetic recording with speech")
    parser.add_argument("--youtube", help="Optional approved public YouTube video with a transcript")
    parser.add_argument("--ca-file", help="CA bundle for a private staging certificate")
    parser.add_argument("--timeout", type=int, default=300, help="Seconds allowed for all worker jobs to finish")
    args = parser.parse_args()
    try:
        require(args.timeout > 0, "Timeout must be positive")
        require(args.pdf.is_file() and args.pdf.stat().st_size > 0, "Provide a non-empty PDF fixture")
        require(not args.audio or args.audio.is_file() and args.audio.stat().st_size > 0, "Provide a non-empty audio fixture")
        options = {"base_url": origin_url(args.origin, "https"), "verify": ssl.create_default_context(cafile=args.ca_file),
                   "trust_env": False, "timeout": 15, "follow_redirects": False}
        with httpx.Client(**options) as owner, httpx.Client(**options) as observer:
            report = check_study(owner, observer, staging_credentials("AXIOM_STAGING_OWNER"),
                                 staging_credentials("AXIOM_STAGING_OBSERVER"), pdf=args.pdf, audio=args.audio,
                                 youtube=args.youtube, timeout=args.timeout)
    except httpx.RequestError as error:
        parser.exit(1, f"Staging study check failed: {type(error).__name__} reaching the staging origin\n")
    except (CheckFailed, ValueError, OSError, httpx.InvalidURL) as error:
        parser.exit(1, f"Staging study check failed: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
