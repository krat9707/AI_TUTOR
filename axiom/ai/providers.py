"""Axiom's chat providers and selectable tutor models."""

import os

from . import cloudflare

PROVIDERS = {
    "groq": {
        "env_key": "GROQ_API_KEY",
        "base_url": "https://api.groq.com/openai/v1",
    },
    "openrouter": {
        "env_key": "OPENROUTER_API_KEY",
        "base_url": "https://openrouter.ai/api/v1",
    },
    "openai": {
        "env_key": "OPENAI_API_KEY",
        "base_url": "https://api.openai.com/v1",
    },
    "cloudflare": {"env_key": "CLOUDFLARE_API_TOKEN"},
}

DEFAULT_MODEL_ID = "groq_qwen"
DEFAULT_MODEL_NAME = "qwen/qwen3.8-27b"

PINNED = [
    {
        "id": DEFAULT_MODEL_ID,
        "label": "Qwen 3.8 27B",
        "provider": "groq",
        "model": DEFAULT_MODEL_NAME,
        "description": "Fast · Groq",
        "badge": "Fast",
        "badge_color": "#1a6eff",
        "doc_capable": True,
    },
    {
        "id": "groq_gpt_oss",
        "label": "GPT-OSS 120B",
        "provider": "groq",
        "model": "openai/gpt-oss-120b",
        "description": "Thinking · Groq",
        "badge": "Smart",
        "badge_color": "#1a6eff",
        "doc_capable": True,
    },
    {
        "id": "openrouter_free",
        "label": "OpenRouter Free",
        "provider": "openrouter",
        "model": "openrouter/free",
        "description": "Free model routing · OpenRouter",
        "badge": "Free",
        "badge_color": "#8b5cf6",
        "doc_capable": True,
    },
    {
        "id": "cloudflare_glm_flash",
        "label": "GLM 4.7 Flash",
        "provider": "cloudflare",
        "model": "@cf/zai-org/glm-4.7-flash",
        "description": "Cloudflare Workers AI",
        "badge": "Fast",
        "badge_color": "#c45b17",
        "doc_capable": True,
    },
    {
        "id": "cloudflare_gemma",
        "label": "Gemma 4 26B",
        "provider": "cloudflare",
        "model": "@cf/google/gemma-4-26b-a4b-it",
        "description": "Cloudflare Workers AI",
        "badge": "Smart",
        "badge_color": "#c45b17",
        "doc_capable": True,
    },
]

_MODEL_ALIASES = {"openrouter_qwen": "openrouter_free"}
_RETIRED_MODELS = {
    "groq": {"llama-3.1-8b-instant", "llama-3.3-70b-versatile", "mixtral-8x7b-32768"},
    "openrouter": {"qwen/qwen3-vl-30b-a3b-thinking"},
}


def get_model(model_id: str | None) -> dict | None:
    if not model_id:
        return None
    model_id = _MODEL_ALIASES.get(model_id, model_id)
    return next((model for model in PINNED if model["id"] == model_id), None)


def get_default() -> dict:
    return next((model for model in PINNED if get_api_key(model["provider"])), PINNED[0])


def get_preferred_model(model_id: str | None) -> dict:
    model = get_model(model_id)
    if model and get_api_key(model["provider"]):
        return model
    return get_default()


def accepts_model(provider: str, model: str) -> bool:
    return any(entry["provider"] == provider and entry["model"] == model for entry in PINNED)


def get_api_key(provider: str) -> str:
    if provider == "cloudflare":
        return cloudflare.api_token()
    config = PROVIDERS.get(provider)
    return os.environ.get(config["env_key"], "").strip() if config else ""


def get_base_url(provider: str) -> str:
    if provider == "cloudflare":
        base = cloudflare.base_url()
        return f"{base}/v1" if base else ""
    return PROVIDERS.get(provider, {}).get("base_url", "")


def available_models() -> list[dict]:
    return [
        {**model, "env_key": PROVIDERS[model["provider"]]["env_key"],
         "available": bool(get_api_key(model["provider"]))}
        for model in PINNED
    ]


def get_doc_models() -> list[dict]:
    return [model for model in available_models() if model["available"] and model["doc_capable"]]
