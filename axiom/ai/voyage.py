"""Send Voyage requests and skip models that are temporarily rate-limited."""

import logging
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock

import requests

from . import cooldowns
from .provider_events import provider_call

log = logging.getLogger(__name__)
EMBED_URL = "https://api.voyageai.com/v1/embeddings"
RERANK_URL = "https://api.voyageai.com/v1/rerank"
MAX_RETRY_SECONDS = 7 * 86400
_rate_limit_lock = Lock()
_rate_limited_until: dict[str, float] = {}


def get_api_key() -> str:
    return os.getenv("VOYAGE_API_KEY", "").strip()


def _retry_after(value: str) -> float:
    if not value:
        return 60
    try:
        delay = int(value)
    except ValueError:
        try:
            deadline = parsedate_to_datetime(value)
            delay = (deadline - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 60
    return min(MAX_RETRY_SECONDS, max(1, delay))


def cooldown_key(url: str, api_key: str, model: str) -> str:
    return cooldowns.provider_key("voyage", url, api_key, model)


def is_rate_limited(key: str) -> bool:
    with _rate_limit_lock:
        if _rate_limited_until.get(key, 0) > time.monotonic():
            return True
        _rate_limited_until.pop(key, None)
    return bool(cooldowns.shared_retry_after(key))


def post(url: str, api_key: str, payload: dict, *, timeout: int) -> dict | None:
    model = payload["model"]
    key = cooldown_key(url, api_key, model)
    if is_rate_limited(key):
        return None

    operation = "reranking" if url == RERANK_URL else "embedding"
    with provider_call("voyage", operation, model=model) as measurement:
        response = requests.post(url, headers={"Authorization": f"Bearer {api_key}"}, json=payload, timeout=timeout)
        measurement.response(response)
        if response.status_code != 429:
            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                measurement.usage(data.get("usage"))
            return data
    delay = _retry_after(response.headers.get("Retry-After", ""))
    with _rate_limit_lock:
        now = time.monotonic()
        previous_until = _rate_limited_until.get(key, 0)
        _rate_limited_until[key] = max(previous_until, now + delay)
        if previous_until <= now:
            log.warning("Voyage rate-limited %s (429). Using fallback for at least %.0f seconds.", model, delay)
    cooldowns.record(key, wait_ms=int(delay * 1000))
    return None
