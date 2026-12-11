"""YouTube source ingestion and timestamped study material."""

import hashlib
import json
import logging
import math
import os
import re
from urllib.parse import parse_qs, urlsplit

import requests

from ..ai.retrieval import RAGHelper
from ..source_state import invalidate_source_artifacts
from . import jobs
from .document_ingestion import source_key
from .errors import ServiceError

log = logging.getLogger(__name__)


def _get_pool_keys():
    keys_str = os.environ.get("SUPADATA_KEYS", "")
    if not keys_str:
        return []

    return [k.strip() for k in keys_str.split(",") if k.strip()]


def _try_supadata_key(api_key, video_id):
    url = f"https://api.supadata.ai/v1/youtube/transcript?url=https://www.youtube.com/watch?v={video_id}"
    try:
        r = requests.get(url, headers={"x-api-key": api_key}, timeout=20, allow_redirects=False)
        if r.status_code == 200:
            return r.json()
        elif r.status_code == 429:
            return None
        elif r.status_code == 401:
            raise RuntimeError("INVALID_KEY")
        else:
            raise RuntimeError("TRANSCRIPT_PROVIDER_ERROR")
    except requests.exceptions.RequestException:
        raise RuntimeError("TRANSCRIPT_NETWORK_ERROR") from None
    except ValueError:
        raise RuntimeError("TRANSCRIPT_PROVIDER_ERROR") from None


def _fetch_yt_transcript(video_id, user):
    if user and user.supadata_key:
        res = _try_supadata_key(user.supadata_key, video_id)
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


def _video_id(url):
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


def add_source(db, user, study, uploads, data):
    video_id = _video_id(data.get("url")) if isinstance(data, dict) else None
    if not video_id:
        raise ServiceError("Enter a valid YouTube video URL")
    canonical = f"https://www.youtube.com/watch?v={video_id}"
    owner_identity = user.uid or study.sid
    session_id = study.id
    old_title = study.video_title if study.youtube_id == video_id else ""
    generation = jobs.supersede(db, study)
    db.commit()
    try:
        payload, key_source = _fetch_yt_transcript(video_id, user)
    except RuntimeError as error:
        code = str(error)
        if code in {"QUOTA_EXHAUSTED", "USER_KEY_EXHAUSTED"}:
            raise ServiceError("Transcript quota exhausted.", 429, code=code) from None
        raise ServiceError("Transcript provider unavailable. Please retry.", 422) from None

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
        raise ServiceError("Transcript content was empty", 422)
    key = source_key(owner_identity, "youtube:" + hashlib.sha256((video_id + "\0" + transcript).encode()).hexdigest())
    index = RAGHelper(cache_dir=uploads)
    try:
        index.load_from_cache_or_raw(transcript, source_key=key)
    except Exception:
        raise ServiceError("Transcript indexing failed. Please retry.", 502) from None
    title = old_title or _fetch_title(canonical)

    current = jobs.lock_generation(db, session_id, generation)
    if current.embed_key != key or current.content_type != "youtube":
        invalidate_source_artifacts(current)
    current.pdf_filename = ""
    current.figures_filename = ""
    current.raw_text = transcript
    current.transcript_json = json.dumps(chunks)
    current.youtube_url = canonical
    current.youtube_id = video_id
    current.video_title = title
    current.content_type = "youtube"
    current.embed_key = key
    db.commit()
    return {"ok": True, "video_id": video_id, "key_source": key_source,
            "transcript_length": len(transcript), "chunks": index.count()}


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
