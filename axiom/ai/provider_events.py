"""Structured provider measurements with an allowlist of fields and no request content."""

import json
import logging
import re
from collections.abc import Mapping
from contextlib import contextmanager
from time import perf_counter, time

import httpx
import requests
from openai import APITimeoutError

log = logging.getLogger("axiom.provider_events")
TOKEN_FIELDS = ("input_tokens", "output_tokens", "total_tokens")
OUTCOMES = ("ok", "rate_limited", "timeout", "error")
_MODEL = re.compile(r"[A-Za-z0-9@_.:/-]{1,160}\Z")


def enable_provider_events():
    if not log.handlers:
        log.addHandler(logging.StreamHandler())
    log.setLevel(logging.INFO)
    log.propagate = False


def _write(event, operation, provider, **fields):
    if log.isEnabledFor(logging.INFO):
        log.info(json.dumps({"event": event, "timestamp": time(), "operation": operation, "provider": provider, **fields},
                            separators=(",", ":"), allow_nan=False))


def fallback(operation, provider):
    """Record the selected fallback as a decision, separate from an attempted provider call."""
    _write("axiom.provider_fallback", operation, provider)


class Measurement:
    def __init__(self):
        self.status = None
        self.outcome = "ok"
        self.tokens = {}

    def response(self, response):
        status = getattr(response, "status_code", None)
        if type(status) is int and 100 <= status <= 599:
            self.status = status
            if status == 429:
                self.outcome = "rate_limited"
            elif status in (408, 504):
                self.outcome = "timeout"
            elif status >= 400:
                self.outcome = "error"

    def usage(self, data):
        for target, names in zip(TOKEN_FIELDS, (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens"),
                                                ("total_tokens",)), strict=True):
            for name in names:
                value = data.get(name) if isinstance(data, Mapping) else getattr(data, name, None)
                if type(value) is int and value >= 0:
                    self.tokens[target] = value
                    break


@contextmanager
def provider_call(provider, operation, *, model=None):
    measurement = Measurement()
    started = perf_counter()
    try:
        yield measurement
    except Exception as error:
        measurement.response(getattr(error, "response", None))
        if isinstance(error, (TimeoutError, APITimeoutError, httpx.TimeoutException, requests.Timeout)):
            measurement.outcome = "timeout"
        elif measurement.outcome == "ok":
            measurement.outcome = "error"
        raise
    finally:
        fields = {"outcome": measurement.outcome, "latency_ms": round(1000 * (perf_counter() - started), 2)}
        if measurement.status is not None:
            fields["http_status"] = measurement.status
        if isinstance(model, str) and _MODEL.fullmatch(model):
            fields["model"] = model
        if measurement.tokens:
            fields["usage"] = measurement.tokens
        _write("axiom.provider_call", operation, provider, **fields)
