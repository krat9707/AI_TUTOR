"""Flask JSON input adapter. Do not return raw validation values or password inputs."""
from flask import request
from .schemas import validate_payload


def parse_json(model):
    return validate_payload(model, request.get_json(silent=True))
