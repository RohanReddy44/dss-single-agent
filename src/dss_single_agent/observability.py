"""Langfuse tracing. Optional: on when LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set.

pydantic-ai emits OpenTelemetry spans (model requests, tool calls incl. the generated
provider tools, tokens); the Langfuse SDK exports them. All this file adds is:
- `setup()`        turn instrumentation on
- `turn_span(...)` one parent span per turn, grouped into a Langfuse session per conversation
- `flush()`        send buffered spans before the process exits
"""

from __future__ import annotations

import os
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

ROOT_NAME = "dss-single-agent"  # every trace, root span and the agent share this name

_client: Any = None


def setup() -> bool:
    global _client
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        return False
    from langfuse import get_client
    from pydantic_ai import Agent

    _client = get_client()
    if not _client.auth_check():
        print("Langfuse: auth check failed — check LANGFUSE_* in .env. Tracing is off.")
        _client = None
        return False
    Agent.instrument_all()
    return True


@contextmanager
def turn_span(session_id: str, user: str, tags: list[str], metadata: dict[str, str]) -> Generator[Any]:
    """Root span for one turn, named ROOT_NAME. Which scenario/turn it was goes in tags + metadata.
    Yields the span (or None when tracing is off)."""
    if _client is None:
        yield None
        return
    from langfuse import propagate_attributes

    with (
        _client.start_as_current_observation(name=ROOT_NAME, as_type="agent", input=user) as span,
        propagate_attributes(session_id=session_id, trace_name=ROOT_NAME, tags=tags, metadata=metadata),
    ):
        yield span


def trace_url() -> str | None:
    return _client.get_trace_url() if _client is not None else None


def flush() -> None:
    if _client is not None:
        _client.flush()
