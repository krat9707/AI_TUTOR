"""Extract text and figures from PDFs and transcribe uploaded audio."""

import base64
import json
import logging
import os
from pathlib import Path

import httpx
import requests

from .ai import cloudflare
from .ai.provider_events import fallback, provider_call

log = logging.getLogger(__name__)
AUDIO_TYPES = {
    "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4",
    "ogg": "audio/ogg", "flac": "audio/flac", "webm": "audio/webm",
    "mp4": "audio/mp4", "mpeg": "audio/mpeg", "mpga": "audio/mpeg",
}
AUDIO_UPLOAD_LIMIT = 25_000_000


def read_pdf_text(path):
    from pypdf import PdfReader

    pages = []
    for number, page in enumerate(PdfReader(path).pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"[Page {number}]\n{text}")
    return "\n\n".join(pages)


def save_ocr_figures(sid: str, pages: list, upload_dir: str) -> int:
    """
    Extract base64 images from OCR pages and save as
    uploads/{sid}_figures.json  →  [{page, id, b64, mime}]
    Returns count of images saved.
    """
    figures = []
    for page in pages:
        pnum = page.get("index", 0) + 1
        for img in page.get("images", []):
            b64 = img.get("image_base64", "")
            if not b64:
                continue
            # Detect mime from base64 header or default to jpeg
            mime = "image/jpeg"
            if b64.startswith("iVBOR"):
                mime = "image/png"
            elif b64.startswith("/9j/"):
                mime = "image/jpeg"
            elif b64.startswith("R0lGOD"):
                mime = "image/gif"
            figures.append({
                "page":  pnum,
                "id":    img.get("id", f"fig_{pnum}_{len(figures)}"),
                "b64":   b64,
                "mime":  mime,
                "top_left_x":  img.get("top_left_x"),
                "top_left_y":  img.get("top_left_y"),
                "width":       img.get("width"),
                "height":      img.get("height"),
            })
    path = Path(upload_dir) / f"{sid}_figures.json"
    if figures:
        with path.open("w", encoding="utf-8") as _f:
            json.dump(figures, _f)
        print(f"[OCR] Saved {len(figures)} figures → {path}", flush=True)
    else:
        path.unlink(missing_ok=True)
    return len(figures)


def transcribe_audio(audio_bytes: bytes, filename: str) -> str | None:
    """Keep Groq Whisper as the primary service, with Workers AI as backup."""
    if text := _transcribe_groq(audio_bytes, filename):
        return text
    if cloudflare.api_token():
        try:
            result = cloudflare.run("@cf/openai/whisper-large-v3-turbo", {
                "audio": base64.b64encode(audio_bytes).decode("ascii"),
                "task": "transcribe",
            }, timeout=120)
            text = result["text"]
            if isinstance(text, str):
                text = text.strip()
                if text:
                    fallback("transcription", "cloudflare")
                    return text
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            log.warning("Workers AI transcription failed: %s", exc)
    return None


def _transcribe_groq(audio_bytes: bytes, filename: str) -> str | None:
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        return None

    ext = os.path.splitext(filename.lower())[1].lstrip(".")
    mime = AUDIO_TYPES.get(ext, "audio/mpeg")

    print(f"[AUDIO] Sending {len(audio_bytes)//1024} KB to Groq Whisper (mime={mime})…", flush=True)
    try:
        with provider_call("groq", "transcription", model="whisper-large-v3-turbo") as measurement:
            r = httpx.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": (filename, audio_bytes, mime)},
                data={"model": "whisper-large-v3-turbo", "response_format": "json"},
                timeout=300,
            )
            measurement.response(r)
            r.raise_for_status()
            data = r.json()
            measurement.usage(data.get("usage"))
            text = data.get("text", "").strip()
            if not text:
                measurement.outcome = "error"
            print(f"[AUDIO] Transcription done: {len(text)} chars", flush=True)
            return text or None
    except Exception as e:
        print(f"[AUDIO] Groq Whisper transcription failed: {e}", flush=True)
        return None
