"""YouTube source ingestion and timestamped study material."""

import hashlib
import json
import logging
import math
import os
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

import requests

from ..ai.retrieval import RAGHelper
from ..ai.provider_events import provider_call
from ..models import StudySession, User
from ..source_state import invalidate_source_artifacts
from . import jobs
from .document_ingestion import source_key
from .errors import ServiceError
from .provider_credentials import stored_supadata_key

log = logging.getLogger(__name__)
TRANSCRIPT_URL = "https://api.supadata.ai/v1/transcript"
TRANSCRIPT_WAIT_SECONDS = 90


def _get_pool_keys():
    keys_str = os.environ.get("SUPADATA_KEYS", "")
    if not keys_str:
        return []

    return [k.strip() for k in keys_str.split(",") if k.strip()]


def _try_supadata_key(api_key, video_id):
    headers = {"x-api-key": api_key}
    params = {"url": f"https://www.youtube.com/watch?v={video_id}", "mode": "native"}
    try:
        with provider_call("supadata", "transcript") as measurement:
            response = requests.get(TRANSCRIPT_URL, params=params, headers=headers, timeout=20, allow_redirects=False)
            measurement.response(response)
        if response.status_code == 429:
            return None
        if response.status_code == 401:
            raise RuntimeError("INVALID_KEY")
        if response.status_code == 206:
            raise RuntimeError("TRANSCRIPT_UNAVAILABLE")
        if response.status_code in (403, 404):
            raise RuntimeError("VIDEO_UNAVAILABLE")
        if response.status_code == 200:
            return response.json()
        if response.status_code == 202:
            payload = response.json()
            job_id = payload.get("jobId") if isinstance(payload, dict) else None
            if isinstance(job_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", job_id):
                return _wait_for_transcript(job_id, headers)
        raise RuntimeError("TRANSCRIPT_PROVIDER_ERROR")
    except requests.exceptions.RequestException:
        raise RuntimeError("TRANSCRIPT_NETWORK_ERROR") from None
    except ValueError:
        raise RuntimeError("TRANSCRIPT_PROVIDER_ERROR") from None


def _wait_for_transcript(job_id, headers):
    deadline = time.monotonic() + TRANSCRIPT_WAIT_SECONDS
    while (remaining := deadline - time.monotonic()) > 1:
        time.sleep(1)
        try:
            with provider_call("supadata", "transcript_poll") as measurement:
                response = requests.get(f"{TRANSCRIPT_URL}/{job_id}", headers=headers,
                                        timeout=min(10, remaining - 1), allow_redirects=False)
                measurement.response(response)
        except requests.exceptions.RequestException:
            continue
        if response.status_code == 429 or response.status_code >= 500:
            continue
        if response.status_code != 200:
            break
        payload = response.json()
        status = payload.get("status") if isinstance(payload, dict) else None
        if status == "completed":
            return payload.get("result") or payload
        if status == "failed":
            error = payload.get("error")
            if error == "transcript-unavailable" or (isinstance(error, dict) and error.get("error") == "transcript-unavailable"):
                raise RuntimeError("TRANSCRIPT_UNAVAILABLE")
            break
        if status not in {"queued", "active"}:
            break
    # The provider accepted this job. Let the learner retry explicitly instead of submitting it again automatically.
    raise RuntimeError("TRANSCRIPT_JOB_UNAVAILABLE")


def _fetch_yt_transcript(video_id, personal_key):
    if personal_key:
        try:
            res = _try_supadata_key(personal_key, video_id)
        except RuntimeError as error:
            if str(error) == "INVALID_KEY":
                raise RuntimeError("USER_KEY_INVALID") from None
            raise
        if res is not None:
            return res, "user"
        raise RuntimeError("USER_KEY_EXHAUSTED")

    pool_keys = _get_pool_keys()
    for key in pool_keys:
        try:
            res = _try_supadata_key(key, video_id)
            if res is not None:
                return res, "pool"
        except RuntimeError as error:
            if str(error) == "INVALID_KEY":
                continue
            raise

    raise RuntimeError("QUOTA_EXHAUSTED")


def video_id_from_url(url):
    if not isinstance(url, str) or len(url) > 2048:
        return None
    try:
        parsed = urlsplit(url.strip())
        if (parsed.scheme not in {"http", "https"} or parsed.username or parsed.password
                or parsed.port not in {None, 80, 443}):
            return None
        host = parsed.hostname
        path = parsed.path.strip("/").split("/")
        if host == "youtu.be" and len(path) == 1:
            candidate = path[0]
        elif host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
            if path == ["watch"]:
                candidate = parse_qs(parsed.query).get("v", [""])[0]
            elif len(path) == 2 and path[0] in {"embed", "shorts", "live"}:
                candidate = path[1]
            else:
                return None
        else:
            return None
        return candidate if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate) else None
    except ValueError:
        return None


@dataclass(frozen=True)
class PreparedYouTube:
    video_id: str
    url: str
    title: str
    transcript: str
    transcript_json: str
    key: str
    key_source: str
    chunks: int

    def publish(self, study):
        if study.embed_key != self.key or study.content_type != "youtube":
            invalidate_source_artifacts(study)
        study.pdf_filename = ""
        study.figures_filename = ""
        study.raw_text = self.transcript
        study.transcript_json = self.transcript_json
        study.youtube_url = self.url
        study.youtube_id = self.video_id
        study.video_title = self.title
        study.content_type = "youtube"
        study.embed_key = self.key

    def result(self):
        return {"ok": True, "video_id": self.video_id, "key_source": self.key_source,
                "transcript_length": len(self.transcript), "chunks": self.chunks}


def prepare_youtube(video_id, personal_key, owner_identity, old_title, uploads):
    canonical = f"https://www.youtube.com/watch?v={video_id}"
    try:
        payload, key_source = _fetch_yt_transcript(video_id, personal_key)
    except RuntimeError as error:
        code = str(error)
        if code in {"QUOTA_EXHAUSTED", "USER_KEY_EXHAUSTED"}:
            raise ServiceError("Transcript quota exhausted.", 429, code=code) from None
        if code == "USER_KEY_INVALID":
            raise ServiceError("Supadata rejected your key.", 403, code=code) from None
        if code == "TRANSCRIPT_UNAVAILABLE":
            raise ServiceError("This video has no available transcript.", 422, code="youtube_no_transcript") from None
        if code == "VIDEO_UNAVAILABLE":
            raise ServiceError("The transcript provider could not access this video.", 422, code="youtube_video_unavailable") from None
        if code == "TRANSCRIPT_JOB_UNAVAILABLE":
            raise ServiceError("The transcript provider did not finish the request.", 422, code="youtube_transcript_incomplete") from None
        raise ServiceError("Transcript provider unavailable. Please retry.", 502,
                           code="youtube_provider_unavailable") from None

    content = payload.get("content") if isinstance(payload, dict) else payload
    if isinstance(content, str):
        content = [content]
    chunks = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append({"text": item, "start": 0})
            elif isinstance(item, dict):
                value = item.get("text", item.get("content"))
                if not isinstance(value, str):
                    continue
                start = _timestamp(item.get("offset"), divisor=1000) if "offset" in item else _timestamp(item.get("start"))
                chunks.append({"text": value, "start": start})
    transcript = " ".join(item["text"] for item in chunks).strip()
    if not transcript:
        raise ServiceError("Transcript content was empty", 422, code="youtube_empty_transcript")
    key = source_key(owner_identity, "youtube:" + hashlib.sha256((video_id + "\0" + transcript).encode()).hexdigest())
    index = RAGHelper(cache_dir=uploads)
    try:
        index.load_from_cache_or_raw(transcript, source_key=key)
    except Exception:
        raise ServiceError("Transcript indexing failed. Please retry.", 502, code="youtube_indexing_failed") from None
    title = old_title or _fetch_title(canonical)
    return PreparedYouTube(video_id, canonical, title, transcript, json.dumps(chunks), key, key_source, index.count())


def prepare_queued_youtube(database, work, source, uploads):
    if work.size != 11:
        raise ServiceError("Invalid staged video", code="missing_or_corrupt_input")
    try:
        video_id = source.read_text(encoding="ascii")
    except (OSError, UnicodeError):
        raise ServiceError("Invalid staged video", code="missing_or_corrupt_input") from None
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or work.name != f"{video_id}.youtube":
        raise ServiceError("Invalid staged video", code="missing_or_corrupt_input")

    with database.session() as db:
        study = db.get(StudySession, work.session_id)
        owner = db.get(User, work.user_id)
        if not study or not owner or study.user_id != owner.id or study.source_generation != work.generation:
            raise ServiceError("Source was replaced or cleared while processing", 409, code="superseded")
        personal_key = stored_supadata_key(db, owner)
        old_title = study.video_title if study.youtube_id == video_id else ""
    return prepare_youtube(video_id, personal_key, work.owner_identity, old_title, uploads)


def chapters(ctx, data):
    study = ctx.study
    if not data.get("force", False) and (saved := _stored_array(study.chapters_json)):
        return {"ok": True, "chapters": saved, "cached": True}
    lines = []
    for chunk in _stored_array(study.transcript_json):
        if isinstance(chunk, dict) and isinstance(chunk.get("text"), str) and (text := chunk["text"].strip()):
            time = _timestamp(chunk.get("start"))
            minutes, seconds = divmod(int(time), 60)
            lines.append((time, f"[{minutes}:{seconds:02d}] {text}"))
    if not lines:
        raise ServiceError("No transcript available to generate chapters from.")
    duration_minutes = lines[-1][0] / 60
    transcript = "\n".join(line for _, line in lines)
    maximum = 40000
    if len(transcript) > maximum:
        step = max(1, len(lines) // (maximum // 60))
        selected = lines[::step]
        if lines[-1] not in selected:
            selected.append(lines[-1])
        transcript = "\n".join(line for _, line in selected)[:maximum]
    handler = ctx.handler()
    prompt = handler.format_prompt("youtube_chapters", duration_minutes=int(duration_minutes),
                                   target_chapters=min(20, max(5, int(duration_minutes / 8))),
                                   transcript=transcript)
    reply = handler.run_tutor_prompt(prompt)
    match = re.search(r"\[.*\]", reply, re.DOTALL)
    if not match:
        raise ServiceError("AI did not return valid chapters.", 422)
    clean = []
    for value in _stored_array(match.group(0)):
        if isinstance(value, dict) and "title" in value:
            clean.append({"title": str(value["title"]).strip(), "summary": str(value.get("summary", "")).strip(),
                          "start": _timestamp(value.get("start"))})
    if not clean:
        raise ServiceError("AI returned empty chapters.", 422)
    clean.sort(key=lambda item: item["start"])
    with ctx.publish() as current:
        current.chapters_json = json.dumps(clean)
    return {"ok": True, "chapters": clean, "cached": False}


def read_transcript(db, study):
    chunks = _stored_array(study.transcript_json)
    chapters = _stored_array(study.chapters_json)
    if not chunks and not chapters:
        raise ServiceError("No transcript available", 404)
    title = study.video_title
    if not title and study.youtube_id and re.fullmatch(r"[A-Za-z0-9_-]{11}", study.youtube_id):
        # Older sessions can fill a missing title without holding a database connection.
        db.expunge(study)
        db.rollback()
        title = _fetch_title(f"https://www.youtube.com/watch?v={study.youtube_id}")
        if title:
            current = jobs.lock_generation(db, study.id, study.source_generation)
            current.video_title = title
            db.commit()
    return {"ok": True, "chunks": chunks, "chapters": chapters, "title": title or study.topic}


def _fetch_title(canonical):
    try:
        response = requests.get("https://www.youtube.com/oembed", params={"url": canonical, "format": "json"},
                                timeout=8, allow_redirects=False)
        payload = response.json() if response.status_code == 200 else None
        if isinstance(payload, dict) and isinstance(payload.get("title"), str):
            return payload["title"][:300]
    except (requests.RequestException, ValueError):
        log.info("YouTube title unavailable")
    return ""


def _timestamp(value, divisor=1):
    try:
        seconds = float(value) / divisor
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    except (TypeError, ValueError, OverflowError):
        pass
    return 0


def _stored_array(raw):
    try:
        result = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    return result if isinstance(result, list) else []
