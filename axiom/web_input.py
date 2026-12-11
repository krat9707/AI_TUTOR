"""Flask JSON input adapter. Do not return raw validation values or password inputs."""
from flask import request
from pydantic import ValidationError

from .services.errors import ServiceError


def parse_json(model):
    return validate_payload(model, request.get_json(silent=True))


def validate_payload(model, payload):
    try:
        return model.model_validate(payload)
    except ValidationError as error:
        # Field names and message types only. Pydantic's raw errors include submitted secrets.
        fields = ", ".join(str(item["loc"][0]) for item in error.errors(include_input=False, include_context=False) if item["loc"])
        raise ServiceError(f"Invalid request fields: {fields}" if fields else "Invalid JSON request") from None
