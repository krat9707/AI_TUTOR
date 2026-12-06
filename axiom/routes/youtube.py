"""YouTube transcript ingestion, retrieval and chapter generation."""

import traceback
import hashlib
import json
import os
import re

import requests
from flask import abort, jsonify, request

from ..auth import current_user, login_required, owned_session
from ..handlers import new_index, session_handler
from ..models import db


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
            raise RuntimeError(f"Supadata error {r.status_code}: {r.text}")
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"Network error: {e}")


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


@login_required
def api_add_youtube(sid):
    """Fetch YouTube transcript using Supadata."""

    u    = current_user()
    s    = owned_session(sid)
    h    = session_handler(s)
    data = request.get_json() or {}
    url  = data.get("url", "").strip()

    print(f"[YT] url received: {repr(url)}", flush=True)

    if not url:
        return jsonify({"ok": False, "error": "No URL received by server."}), 400

    # ── Extract video ID ───────────────────────────────────────────────────
    patterns = [
        r"(?:v=)([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"embed/([A-Za-z0-9_-]{11})",
        r"shorts/([A-Za-z0-9_-]{11})",
        r"live/([A-Za-z0-9_-]{11})",
    ]
    video_id = None
    for p in patterns:
        m = re.search(p, url)
        if m:
            video_id = m.group(1)
            break

    print(f"[YT] video_id: {repr(video_id)}", flush=True)

    if not video_id:
        return jsonify({
            "ok": False,
            "error": f"Could not extract a video ID from URL: {url!r}. Supported formats: youtube.com/watch?v=ID, youtu.be/ID, shorts/ID, live/ID"
        }), 400

    transcript_text = None
    key_source = None

    try:
        t_data, key_source = _fetch_yt_transcript(video_id, u)

        # t_data could be {"content": [...]} or directly [...]
        if isinstance(t_data, dict) and "content" in t_data:
            chunks_or_text = t_data["content"]
        else:
            chunks_or_text = t_data

        if isinstance(chunks_or_text, list):
            # Normalize chunks to always have "text" and "start" (in seconds)
            normalized_chunks = []
            for c in chunks_or_text:
                if isinstance(c, dict):
                    text = c.get("text", c.get("content", str(c)))
                    start = 0.0
                    try:
                        if "offset" in c:
                            start = float(c["offset"]) / 1000.0
                        elif "start" in c:
                            start = float(c["start"])
                    except (ValueError, TypeError):
                        pass

                    normalized_chunks.append({"text": text, "start": start})
                else:
                    normalized_chunks.append({"text": str(c), "start": 0})

            s.transcript_json = json.dumps(normalized_chunks)
            transcript_text = " ".join([c["text"] for c in normalized_chunks])
        else:
            # It's a single string
            transcript_text = str(chunks_or_text)
            s.transcript_json = json.dumps([{"text": transcript_text, "start": 0}])

    except RuntimeError as e:
        err = str(e)
        print(f"[YT] Caught RuntimeError: {err}", flush=True)
        if err in ("QUOTA_EXHAUSTED", "USER_KEY_EXHAUSTED"):
            return jsonify({"ok": False, "error_code": err, "error": "Transcript quota exhausted."}), 429
        return jsonify({"ok": False, "error": err}), 422

    if not transcript_text:
        print("[YT] Transcript content was empty.", flush=True)
        abort(500)

    # ── Persist transcript to DB NOW (before RAG) so restart always works ──
    s.raw_text     = transcript_text
    s.youtube_url  = url
    s.youtube_id   = video_id
    s.content_type = "youtube"
    # video_id is deterministic — same video always hits same cache entry
    s.embed_key = hashlib.sha256(video_id.encode()).hexdigest()[:16]
    db.session.commit()

    # ── Index into RAG ─────────────────────────────────────────────────────
    print("[YT] Indexing transcript into RAG...", flush=True)
    ok = False
    try:
        h.rag_helper = new_index()
        h.rag_helper.load_raw(transcript_text, source_key=s.embed_key)
        ok = bool(h.rag_helper.count())
    except Exception as e:
        print(f"[YT] RAG indexing failed (non-fatal): {e}", flush=True)
        ok = False

    if ok:
        # Try to grab video title via oEmbed (no auth required)
        if not s.video_title:
            try:
                oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
                resp = requests.get(oembed_url, timeout=8)
                if resp.status_code == 200:
                    s.video_title = resp.json().get("title", "")[:300]
            except Exception as ce:
                print(f"[YT] Title fetch skipped: {ce}", flush=True)
        db.session.commit()

    print(f"[YT] Done. ok={ok}, key_source={key_source}", flush=True)
    return jsonify({
        "ok": ok,
        "video_id": video_id,
        "key_source": key_source,
        "transcript_length": len(transcript_text),
        "chunks": h.get_document_count() if ok else 0,
    })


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

        prompt = (
            "You are analyzing a timestamped video transcript. "
            f"The video is approximately {int(video_dur_mins)} minutes long. "
            "Split it into logical chapters/sections based on topic changes.\n\n"
            "RULES:\n"
            "- Each chapter's \"start\" must be the EXACT timestamp (in seconds) from the transcript where that topic begins.\n"
            f"- Provide exactly {target_chapters} chapters spread evenly across the ENTIRE video duration — do NOT cluster all chapters at the beginning.\n"
            "- The chapters MUST span the full video from start to end. The last chapter should start near the end of the video.\n"
            "- Return ONLY a valid JSON array — no explanation, no markdown, no backticks.\n\n"
            "FORMAT:\n"
            '[{"title":"Chapter title","summary":"1-2 sentence summary","start":0},{"title":"Next chapter","summary":"summary","start":145}]\n\n'
            f"TIMESTAMPED TRANSCRIPT:\n{stamped_transcript}"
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
