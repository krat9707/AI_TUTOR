"""Report configured provider cooldowns without sending inference requests."""

from . import cloudflare, cooldowns, voyage
from .embeddings import voyage_embedding_model
from .reranking import voyage_rerank_model


def provider_status(database):
    workers_configured = bool(cloudflare.api_token())
    key = voyage.get_api_key()

    def voyage_status(url, model):
        wait = cooldowns.retry_after(database, voyage.cooldown_key(url, key, model)) if key else None
        return {"model": model, "retry_after_seconds": wait}

    return {
        "cloudflare_workers_ai": {
            "configured": workers_configured,
            "retry_after_seconds": cooldowns.retry_after(database, cloudflare.account_cooldown_key())
            if workers_configured else None,
        },
        "voyage": {
            "configured": bool(key),
            "embeddings": voyage_status(voyage.EMBED_URL, voyage_embedding_model()),
            "reranking": voyage_status(voyage.RERANK_URL, voyage_rerank_model()),
        },
    }
