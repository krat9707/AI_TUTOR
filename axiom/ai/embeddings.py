"""Cloudflare Workers AI text embeddings with a Voyage fallback."""

import logging
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context

import numpy as np
import requests

from . import cloudflare, voyage

log = logging.getLogger(__name__)
EMBED_MODEL = "voyage-4-lite"
VOYAGE_MODELS = {EMBED_MODEL, "voyage-4", "voyage-4-large", "voyage-code-4"}
CLOUDFLARE_MODEL = "@cf/baai/bge-m3"
BATCH_SIZE = 128
DIMENSIONS = 1024
_BATCH_CONCURRENCY = 4


def voyage_embedding_model() -> str:
    model = os.getenv("VOYAGE_EMBED_MODEL", "").strip()
    return model if model in VOYAGE_MODELS else EMBED_MODEL


def embedding_models(*, include_rate_limited: bool = False) -> dict[str, str]:
    """Return the configured models in order of preference."""
    models = {}
    token = cloudflare.api_token()
    if token and (include_rate_limited or not cloudflare.daily_limit_reached()):
        models[CLOUDFLARE_MODEL] = token
    if key := voyage.get_api_key():
        model = voyage_embedding_model()
        if include_rate_limited or not voyage.is_rate_limited(voyage.cooldown_key(voyage.EMBED_URL, key, model)):
            models[model] = key
    return models


def _embed_batch(texts: list[str], api_key: str, input_type: str, model: str) -> np.ndarray | None:
    try:
        if model == CLOUDFLARE_MODEL:
            data = cloudflare.post("v1/embeddings", {"model": model, "input": texts})["data"]
        else:
            result = voyage.post(voyage.EMBED_URL, api_key, {
                "model": model, "input": texts, "input_type": input_type,
                "output_dimension": DIMENSIONS,
            }, timeout=20)
            if result is None:
                return None
            data = result["data"]

        ordered = sorted(data, key=lambda item: item["index"])
        vectors = np.asarray([item["embedding"] for item in ordered], dtype=np.float32)
        if [item["index"] for item in ordered] != list(range(len(texts))) or vectors.shape != (len(texts), DIMENSIONS):
            raise ValueError("Unexpected embedding indices or dimensions")
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        if not np.all(np.isfinite(norms) & (norms > 0)):
            raise ValueError("Invalid embedding norms")
        return vectors / norms
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        log.warning("Embedding request for %s failed: %s", model, exc)
        return None


def embed_chunks(texts: list[str], api_key: str, model: str = EMBED_MODEL) -> np.ndarray | None:
    if not texts:
        return np.zeros((0, DIMENSIONS), dtype=np.float32)

    vectors = np.empty((len(texts), DIMENSIONS), dtype=np.float32)
    window = _BATCH_CONCURRENCY * BATCH_SIZE
    with ThreadPoolExecutor(max_workers=_BATCH_CONCURRENCY) as pool:
        for start in range(0, len(texts), window):
            stop = min(start + window, len(texts))
            futures = {}
            for offset in range(start, stop, BATCH_SIZE):
                batch = texts[offset:offset + BATCH_SIZE]
                future = pool.submit(copy_context().run, _embed_batch, batch, api_key, "document", model)
                futures[future] = offset
            # Stop before submitting further batches when a provider fails.
            for future in as_completed(futures):
                batch_vectors = future.result()
                if batch_vectors is None:
                    for pending in futures:
                        pending.cancel()
                    return None
                offset = futures[future]
                vectors[offset:offset + len(batch_vectors)] = batch_vectors
    return vectors


def embed_query(text: str, api_key: str, model: str = EMBED_MODEL) -> np.ndarray | None:
    vectors = _embed_batch([text], api_key, "query", model)
    return vectors[0] if vectors is not None else None
