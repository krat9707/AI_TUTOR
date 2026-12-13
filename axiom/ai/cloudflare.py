"""Cloudflare Workers AI account configuration and inference requests."""

import os
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

import requests

from . import cooldowns
from .provider_events import provider_call

_exhausted_days: dict[str, date] = {}


def account_cooldown_key() -> str:
    return cooldowns.provider_key("cloudflare", base_url())


def daily_limit_reached() -> bool:
    account_url = base_url()
    return bool(account_url and (_exhausted_days.get(account_url) == datetime.now(timezone.utc).date()
                                 or cooldowns.shared_retry_after(account_cooldown_key())))


def base_url() -> str:
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    return f"https://api.cloudflare.com/client/v4/accounts/{quote(account, safe='')}/ai" if account else ""


def api_token() -> str:
    if not base_url():
        return ""
    return os.getenv("CLOUDFLARE_API_TOKEN", "").strip() or os.getenv("CLOUDFLARE_API_KEY", "").strip()


def check_daily_quota():
    if daily_limit_reached():
        raise ValueError("Workers AI daily quota is exhausted")


def observe_quota(response):
    if response.status_code != 429:
        return
    try:
        body = response.json()
    except ValueError:
        return
    if not isinstance(body, dict):
        return
    errors = body.get("errors")
    candidates = [body.get("error"), *(errors if isinstance(errors, list) else [])]
    if not any(isinstance(error, dict) and error.get("code") in (3036, "3036") for error in candidates):
        return
    now = datetime.now(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    _exhausted_days[base_url()] = now.date()
    cooldowns.record(account_cooldown_key(), until_ms=int(midnight.timestamp() * 1000))


def post(path: str, payload: dict, *, timeout: int = 20):
    check_daily_quota()
    model = payload.get("model") if path == "v1/embeddings" else path.removeprefix("run/")
    operation = {"v1/embeddings": "embedding", "run/@cf/baai/bge-reranker-base": "reranking",
                 "run/@cf/openai/whisper-large-v3-turbo": "transcription"}.get(path, "inference")
    with provider_call("cloudflare", operation, model=model) as measurement:
        response = requests.post(
            f"{base_url()}/{path}", json=payload, timeout=timeout,
            headers={"Authorization": f"Bearer {api_token()}"},
        )
        measurement.response(response)
        observe_quota(response)
        response.raise_for_status()
        data = response.json()
        if data.get("success") is False:
            raise ValueError("Workers AI reported an inference failure")
        measurement.usage(data.get("usage"))
        return data


def run(model: str, payload: dict, *, timeout: int = 20):
    return post(f"run/{model}", payload, timeout=timeout)["result"]
