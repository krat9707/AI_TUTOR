"""Rerank a shortlist with Workers AI, then Voyage if needed."""

import logging
import os

import requests

from . import cloudflare, voyage
from .provider_events import fallback

log = logging.getLogger(__name__)


def voyage_rerank_model() -> str:
    model = os.getenv("VOYAGE_RERANK_MODEL", "").strip()
    return model if model in {"rerank-3", "rerank-3-lite"} else "rerank-3-lite"


def _select(candidates: list[str], indices: list[int], count: int) -> list[str]:
    if len(indices) != count or len(set(indices)) != count or any(
        type(index) is not int or not 0 <= index < len(candidates) for index in indices
    ):
        raise ValueError("Invalid reranking indices")
    return [candidates[index] for index in indices]


def rerank(query: str, candidates: list[str], k: int) -> list[str] | None:
    if len(candidates) < 2:
        return None
    count = min(k, len(candidates))
    cloudflare_configured = bool(cloudflare.api_token())
    if cloudflare_configured and not cloudflare.daily_limit_reached():
        try:
            result = cloudflare.run("@cf/baai/bge-reranker-base", {
                "query": query, "contexts": [{"text": text} for text in candidates], "top_k": count,
            }, timeout=8)
            rows = result if isinstance(result, list) else result["response"]
            ordered = sorted(rows, key=lambda row: row["score"], reverse=True)[:count]
            return _select(candidates, [row["id"] for row in ordered], count)
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            log.warning("Workers AI reranking failed: %s", exc)

    key = voyage.get_api_key()
    if key:
        try:
            result = voyage.post(voyage.RERANK_URL, key, {
                "model": voyage_rerank_model(), "query": query, "documents": candidates,
                "top_k": count, "return_documents": False, "truncation": True,
            }, timeout=8)
            if result is not None:
                selected = _select(candidates, [row["index"] for row in result["data"]], count)
                if cloudflare_configured:
                    fallback("reranking", "voyage")
                return selected
        except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
            log.warning("Voyage reranking failed: %s", exc)
    if cloudflare_configured or key:
        fallback("reranking", "local_ranking")
    return None
