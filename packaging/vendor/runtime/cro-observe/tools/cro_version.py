"""Versions attached to new observations and evaluation reports."""

VERSION = "0.2.5"
POLICY_REVISION = "cro-first-1"
EVALUATION_SCHEMA = 2
BENCHMARK_VERSION = "cro007-1"
DEFAULT_RETRIEVAL_CAP = 4096
MAX_RETRIEVAL_CAP = 32768
BOUND_DIAGNOSTICS = frozenset((
    "selected output exceeds byte limit; select narrower fields",
    "selected lines exceed byte limit; select narrower ranges",
    "profile summary exceeds 4096 bytes",
))


def retrieval_cap(view, value=None):
    if view not in ("lines", "projection"):
        return None
    if value is None:
        return DEFAULT_RETRIEVAL_CAP
    return value if type(value) is int and 128 <= value <= MAX_RETRIEVAL_CAP else None


class RetrievalLimit(ValueError):
    """A requested evidence selection exceeded its explicit output bound."""
