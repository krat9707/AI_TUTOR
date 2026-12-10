"""YouTube transcript ingestion, retrieval and chapter generation."""

import traceback
import hashlib
import json
import math
import os
import re
from urllib.parse import parse_qs, urlsplit

import requests
from flask import abort, jsonify, request

from ..auth import current_user, login_required, owned_session
from ..handlers import new_index, session_handler
from ..web_db import db
from ..source_state import invalidate_source_artifacts
from ..services import jobs
from ..services.document_ingestion import source_key


def _get_pool_keys():
    keys_str = os.environ.get("SUPADATA_KEYS", "")
    if not keys_str:
        return []

    return [k.strip() for k in keys_str.split(",") if k.strip()]


def _try_supadata_key(api_key, video_id):
    url = f"https://api.supadata.ai/v1/youtube/transcript?url=https://www.youtube.com/watch?v={video_id}"
    try:
        r = requests.get(url, headers={"x-api-key": api_key}, timeout=20)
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
        print("[YT] Using user's personal Supadata API key...", flush=True)
        res = _try_supadata_key(user.supadata_key, video_id)
        if res is not None:
            return res, "user"
        raise RuntimeError("USER_KEY_EXHAUSTED")

    pool_keys = _get_pool_keys()
    for key in pool_keys:
        print("[YT] Using app's pool Supadata API key...", flush=True)
        try:
            res = _try_supadata_key(key, video_id)
            if res is not None:
                return res, "pool"
        except RuntimeError as e:
            if str(e) == "INVALID_KEY":
                continue
            raise e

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


@login_required
def api_add_youtube(sid):
    """Fetch and index YouTube content; fence publication against source replacement."""
    user = current_user()
    study = owned_session(sid)
    data = request.get_json(silent=True)
    video_id = _video_id(data.get("url")) if isinstance(data, dict) else None
    if not video_id:
        return jsonify(ok=False, error="Enter a valid YouTube video URL"), 400
    canonical = f"https://www.youtube.com/watch?v={video_id}"
    owner_identity = user.uid or sid
    session_id = study.id
    old_title = study.video_title if study.youtube_id == video_id else ""
    generation = jobs.supersede(db.session, study)
    db.session.commit()
    try:
        payload, key_source = _fetch_yt_transcript(video_id, user)
    except RuntimeError as error:
        code = str(error)
        if code in {"QUOTA_EXHAUSTED", "USER_KEY_EXHAUSTED"}:
            return jsonify(ok=False, error_code=code, error="Transcript quota exhausted."), 429
        return jsonify(ok=False, error="Transcript provider unavailable. Please retry."), 422
    content = payload.get("content") if isinstance(payload, dict) else payload
    chunks = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                chunks.append({"text": item, "start": 0})
            elif isinstance(item, dict):
                value = item.get("text", item.get("content"))
                if not isinstance(value, str):
                    continue
                try:
                    start = float(item["offset"]) / 1000 if "offset" in item else float(item.get("start", 0))
                    if not math.isfinite(start) or start < 0:
                        start = 0
                except (TypeError, ValueError):
                    start = 0
                chunks.append({"text": value, "start": start})
    elif isinstance(content, str):
        chunks = [{"text": content, "start": 0}]
    transcript = " ".join(item["text"] for item in chunks).strip()
    if not transcript:
        return jsonify(ok=False, error="Transcript content was empty"), 422
    key = source_key(owner_identity, "youtube:" + hashlib.sha256((video_id + "\0" + transcript).encode()).hexdigest())
    try:
        index = new_index()
        index.load_from_cache_or_raw(transcript, source_key=key)
    except Exception:
        return jsonify(ok=False, error="Transcript indexing failed. Please retry."), 502
    title = old_title
    if not title:
        try:
            response = requests.get("https://www.youtube.com/oembed", params={"url": canonical, "format": "json"}, timeout=8)
            info = response.json() if response.status_code == 200 else None
            if isinstance(info, dict) and isinstance(info.get("title"), str):
                title = info["title"][:300]
        except (requests.RequestException, ValueError, TypeError):
            pass
    study = jobs.lock_generation(db.session, session_id, generation)
    if study.embed_key != key or study.content_type != "youtube":
        invalidate_source_artifacts(study)
    study.pdf_filename = ""
    study.figures_filename = ""
    study.raw_text = transcript
    study.transcript_json = json.dumps(chunks)
    study.youtube_url = canonical
    study.youtube_id = video_id
    study.video_title = title
    study.content_type = "youtube"
    study.embed_key = key
    db.session.commit()
    return jsonify(ok=True, video_id=video_id, key_source=key_source,
                   transcript_length=len(transcript), chunks=index.count())


@login_required
def api_yt_chapters(sid):
    """Generate AI chapters from the timestamped YouTube transcript."""

    s = owned_session(sid)

    data = request.get_json(silent=True) or {}
    force = bool(data.get("force", False))

    # Return cached chapters if they exist (unless force-regenerating)
    if not force and s.chapters_json:
        try:
            cached = json.loads(s.chapters_json)
            if cached:
                return jsonify({"ok": True, "chapters": cached, "cached": True})
        except Exception:
            pass

    # Clear stale cache when force-regenerating
    if force:
        s.chapters_json = ""
        db.session.commit()

    if not s.transcript_json:
        return jsonify({"ok": False, "error": "No transcript available to generate chapters from."}), 400

    h = session_handler(s)

    try:
        # Build a timestamped transcript summary for the AI
        chunks = json.loads(s.transcript_json)

        # Build ALL timestamped lines first
        all_lines = []
        for c in chunks:
            t = float(c.get("start", 0))
            m, sec = int(t // 60), int(t % 60)
            text = c.get("text", "").strip()
            if text:
                all_lines.append((t, f"[{m}:{sec:02d}] {text}"))

        # Determine video duration and target chapter count
        video_dur_secs = all_lines[-1][0] if all_lines else 0
        video_dur_mins = video_dur_secs / 60
        # 1 chapter per ~8 minutes, min 5, max 20
        target_chapters = min(20, max(5, int(video_dur_mins / 8)))

        # Sample the transcript evenly across its full length to stay within
        # token budget (~40k chars) while covering the entire video.
        # We take evenly-spaced lines so every part of the video is represented.
        MAX_CHARS = 40000
        joined_full = "\n".join(l for _, l in all_lines)
        if len(joined_full) <= MAX_CHARS:
            stamped_transcript = joined_full
        else:
            # Pick evenly-spaced lines to cover start → end
            n = len(all_lines)
            step = max(1, n // (MAX_CHARS // 60))  # ~60 chars per line estimate
            sampled = [all_lines[i] for i in range(0, n, step)]
            # Always include the very last line so end of video is anchored
            if all_lines[-1] not in sampled:
                sampled.append(all_lines[-1])
            stamped_transcript = "\n".join(l for _, l in sampled)
            # Final safety truncation (shouldn't be needed but just in case)
            if len(stamped_transcript) > MAX_CHARS:
                stamped_transcript = stamped_transcript[:MAX_CHARS]

        prompt = h.format_prompt(
            "youtube_chapters",
            duration_minutes=int(video_dur_mins),
            target_chapters=target_chapters,
            transcript=stamped_transcript,
        )

        result = h.run_tutor_prompt(prompt)

        # Parse the JSON array from the AI response
        m = re.search(r'\[.*\]', result, re.DOTALL)
        if not m:
            return jsonify({"ok": False, "error": "AI did not return valid chapters."}), 422

        chapters = json.loads(m.group(0))

        # Validate and clean up
        clean = []
        for c in chapters:
            if isinstance(c, dict) and "title" in c:
                clean.append({
                    "title": str(c.get("title", "")).strip(),
                    "summary": str(c.get("summary", "")).strip(),
                    "start": float(c.get("start", 0)),
                })
        if not clean:
            return jsonify({"ok": False, "error": "AI returned empty chapters."}), 422

        # Sort by start time
        clean.sort(key=lambda x: x["start"])

        # Cache to DB
        s.chapters_json = json.dumps(clean)
        db.session.commit()

        print(f"[YT-Chapters] Generated {len(clean)} AI chapters for {sid}", flush=True)
        return jsonify({"ok": True, "chapters": clean, "cached": False})

    except Exception as e:
        print(f"[YT-Chapters] Error: {e}\n{traceback.format_exc()}", flush=True)
        return jsonify({"ok": False, "error": str(e)}), 500


@login_required
def api_transcript(sid):
    """Return transcript chunks + chapters. Fetches chapters live if not cached."""
    s = owned_session(sid)
    chunks   = []
    chapters = []

    try:
        if s.transcript_json:
            chunks = json.loads(s.transcript_json)
    except Exception:
        pass

    # Try cached chapters first
    try:
        if s.chapters_json:
            chapters = json.loads(s.chapters_json)
    except Exception:
        pass

    # If no chapters cached and we have a video_id, try fetching title via oEmbed
    if not s.video_title and s.youtube_id:
        try:
            oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={s.youtube_id}&format=json"
            resp = requests.get(oembed_url, timeout=8)
            if resp.status_code == 200:
                s.video_title = resp.json().get("title", "")[:300]
                db.session.commit()
        except Exception as ce:
            print(f"[YT] Title fetch skipped: {ce}", flush=True)

    if not chunks and not chapters:
        return jsonify({"ok": False, "error": "No transcript available"}), 404

    return jsonify({
        "ok": True,
        "chunks":   chunks,
        "chapters": chapters,
        "title":    s.video_title or s.topic
    })


def register_routes(app):
    app.add_url_rule("/api/session/<sid>/add_youtube", view_func=api_add_youtube, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/yt_chapters", view_func=api_yt_chapters, methods=["POST"])
    app.add_url_rule("/api/session/<sid>/transcript", view_func=api_transcript, methods=["GET"])
