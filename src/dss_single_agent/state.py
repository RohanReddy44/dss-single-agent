"""Per-session and per-turn state, shared by the tools and the agent.

- `Session`    lives across turns: client context, discovery cache, message history
- `Trace`      lives for one turn: what the tools did, for the REPL / scenario runner
- `Deps`       what every tool receives as `ctx.deps`
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic_ai.messages import ModelMessage

from .registry import Capability

if TYPE_CHECKING:
    from .network import Network


@dataclass(frozen=True)
class Offer:
    """One provider (catalog) and the resources it advertised for one capability."""

    capability: Capability
    catalog: dict
    resources: tuple[dict, ...]

    @property
    def provider_id(self) -> str:
        return self.catalog.get("provider", {}).get("id", "?")

    @property
    def provider_name(self) -> str:
        return self.catalog.get("provider", {}).get("descriptor", {}).get("name") or self.catalog.get("descriptor", {}).get("name", "")

    def resource(self, resource_id: str) -> dict | None:
        return next((r for r in self.resources if r["id"] == resource_id), None)


@dataclass
class Session:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    context: dict[str, Any] = field(default_factory=dict)  # lat, lon from the client
    discovered: dict[str, list[Offer]] = field(default_factory=dict)  # capability -> resources (the cache)
    apis: set[str] = field(default_factory=set)  # discovered stub_apis capabilities
    # tool calls paused for the farmer's YES (pydantic-ai DeferredToolRequests); valid for the next message only
    pending_approval: list[str] = field(default_factory=list)  # tool_call_ids
    history: list[ModelMessage] = field(default_factory=list)


@dataclass
class ToolCall:
    step: int
    name: str
    args: dict
    result: Any
    ms: float
    capability: str | None = None
    sent: dict | None = None  # provider tools: the resourceAttributes sent to /select


@dataclass
class Trace:
    """What happened in one turn."""

    offered: dict[int, list[str]] = field(default_factory=dict)  # run_step -> tool names offered
    calls: list[ToolCall] = field(default_factory=list)
    discover: list[dict] = field(default_factory=list)  # {capability, cache_hit}
    sources: list[str] = field(default_factory=list)  # source ids returned this turn
    step_ms: list[float] = field(default_factory=list)  # per model request

    def record(self, step: int, name: str, args: dict, result: Any, started: float, **extra: Any) -> None:
        self.calls.append(ToolCall(step, name, args, result, (time.perf_counter() - started) * 1000, **extra))


@dataclass
class Deps:
    session: Session
    net: Network
    trace: Trace
