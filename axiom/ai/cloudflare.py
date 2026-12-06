"""Cloudflare Workers AI account configuration and inference requests."""

import os
from datetime import date, datetime, timezone
from urllib.parse import quote

import requests

_exhausted_days: dict[str, date] = {}


def daily_limit_reached() -> bool:
    return _exhausted_days.get(base_url()) == datetime.now(timezone.utc).date()


def base_url() -> str:
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    return f"https://api.cloudflare.com/client/v4/accounts/{quote(account, safe='')}/ai" if account else ""


def api_token() -> str:
    if not base_url():
        return ""
    return os.getenv("CLOUDFLARE_API_TOKEN", "").strip() or os.getenv("CLOUDFLARE_API_KEY", "").strip()


def post(path: str, payload: dict, *, timeout: int = 20):
    account_url = base_url()
    today = datetime.now(timezone.utc).date()
    if _exhausted_days.get(account_url) == today:
        raise ValueError("Workers AI daily quota is exhausted")

    response = requests.post(
        f"{account_url}/{path}", json=payload, timeout=timeout,
        headers={"Authorization": f"Bearer {api_token()}"},
    )
    if response.status_code == 429:
        try:
            error_body = response.json()
            errors = error_body.get("errors", []) + [error_body.get("error")]
            if any(isinstance(error, dict) and error.get("code") in (3036, "3036") for error in errors):
                _exhausted_days[account_url] = today
        except (AttributeError, TypeError, ValueError):
            pass
    response.raise_for_status()
    data = response.json()
    if data.get("success") is False:
        raise ValueError("Workers AI reported an inference failure")
    return data


def run(model: str, payload: dict, *, timeout: int = 20):
    return post(f"run/{model}", payload, timeout=timeout)["result"]
