"""Atomically meter sensitive requests with short-lived, pseudonymous database keys."""

import hmac
import ipaddress
from dataclasses import dataclass
from math import ceil

from sqlalchemy import case, delete, select

from .expiring_state import clock_ms as _clock_ms, entries as _budgets, insert_entry
from .services.errors import ServiceError


class RateLimited(ServiceError):
    def __init__(self, retry_after):
        super().__init__("Too many requests. Please wait a moment and try again.", 429, code="rate_limited")
        self.retry_after = retry_after


@dataclass(frozen=True)
class Budget:
    name: str
    burst: int
    window_seconds: int = 60

    def __post_init__(self):
        if not (1 <= self.burst <= 10000 and self.window_seconds > 0):
            raise ValueError(f"Invalid request rate limit for {self.name}")

    @property
    def interval_ms(self):
        return ceil(self.window_seconds * 1000 / self.burst)


def client_network(host: str | None) -> str:
    """Use the ASGI peer. IPv6 privacy addresses share a /64 budget."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        return str(address.ipv4_mapped or ipaddress.ip_network((address, 64), strict=False))
    return str(address)


class RequestRateLimits:
    def __init__(self, config):
        secret = config["SECRET_KEY"]
        self._secret = secret.encode() if isinstance(secret, str) else secret
        self.login_network = Budget("login_network", config["AXIOM_LOGIN_NETWORK_BURST"])
        self.login_account = Budget("login_account", config["AXIOM_LOGIN_ACCOUNT_BURST"])
        self.signup = Budget("signup", config["AXIOM_SIGNUP_NETWORK_BURST"], 3600)
        self.oauth_start = Budget("oauth_start", config["AXIOM_OAUTH_NETWORK_BURST"])
        self.oauth_callback = Budget("oauth_callback", config["AXIOM_OAUTH_NETWORK_BURST"])
        self.password = Budget("password", config["AXIOM_PASSWORD_BURST"])
        self.tutor = Budget("tutor", config["AXIOM_TUTOR_REQUEST_BURST"])
        self.source = Budget("source", config["AXIOM_SOURCE_REQUEST_BURST"])

    def take(self, db, budget, subject):
        """Commit one allowance before expensive work. Call with no pending learner writes."""
        key = hmac.digest(self._secret, f"axiom-request-v1\0{budget.name}\0{subject}".encode(), "sha256").hex()
        dialect = db.get_bind().dialect.name
        now = _clock_ms(dialect)
        interval = budget.interval_ms
        allowed_through = now + (budget.burst - 1) * interval
        next_at = _budgets.c.next_at_ms
        # One upsert per reservation. A denied conflict leaves the bucket unchanged.
        query = insert_entry(dialect, key, now + interval).on_conflict_do_update(
            index_elements=[_budgets.c.key], set_={"next_at_ms": case((next_at > now, next_at), else_=now) + interval},
            where=next_at <= allowed_through,
        ).returning(next_at)
        if db.scalar(query) is None:
            remaining_ms = db.scalar(select(next_at - allowed_through).where(_budgets.c.key == key))
            db.rollback()
            raise RateLimited(max(1, ceil(remaining_ms / 1000)))
        db.commit()


def prune_expired(database, limit=500):
    """Remove a bounded batch of expired budgets and provider cooldowns."""
    with database.transaction() as db:
        dialect = db.get_bind().dialect.name
        expired = _budgets.c.next_at_ms <= _clock_ms(dialect)
        oldest = select(_budgets.c.key).where(expired).order_by(_budgets.c.next_at_ms).limit(limit)
        if dialect == "postgresql":
            oldest = oldest.with_for_update(skip_locked=True)
        return db.execute(delete(_budgets).where(_budgets.c.key.in_(oldest), expired)).rowcount
