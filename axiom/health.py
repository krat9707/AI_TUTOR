"""Shared database probe for both web runtimes."""

from .migrations import assert_current


def database_ready(engine):
    try:
        assert_current(engine)
    except Exception:
        return False
    return True
