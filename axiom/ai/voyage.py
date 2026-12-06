"""Send Voyage requests and skip models that are temporarily rate-limited."""

import logging
import os
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from threading import Lock

import requests

log = logging.getLogger(__name__)
_rate_limit_lock = Lock()
_rate_limited_until: dict[tuple[str, str], float] = {}


def get_api_key() -> str:
    return os.getenv("VOYAGE_API_KEY", "").strip()


def _retry_after(value: str) -> float:
    if not value:
        return 60
    try:
        return max(1, int(value))
    except ValueError:
        try:
            deadline = parsedate_to_datetime(value)
            return max(1, (deadline - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 60


def post(url: str, api_key: str, payload: dict, *, timeout: int) -> dict | None:
    model = payload["model"]
    key = (api_key, model)
    with _rate_limit_lock:
        if _rate_limited_until.get(key, 0) > time.monotonic():
            return None

    response = requests.post(url, headers={"Authorization": f"Bearer {api_key}"},
                             json=payload, timeout=timeout)
    if response.status_code == 429:
        delay = _retry_after(response.headers.get("Retry-After", ""))
        with _rate_limit_lock:
            now = time.monotonic()
            previous_until = _rate_limited_until.get(key, 0)
            _rate_limited_until[key] = max(previous_until, now + delay)
            if previous_until <= now:
                log.warning("Voyage rate-limited %s (429). Using fallback for at least %.0f seconds.", model, delay)
        return None
    response.raise_for_status()
    return response.json()
