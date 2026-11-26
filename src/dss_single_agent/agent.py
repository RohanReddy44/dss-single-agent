"""The single agent: one pydantic-ai loop. Tools live in tools.py, the prompt in prompts/system.j2.

step 1  discover(capability) [+ resolve_location(place)]   in parallel
step 2  <generated provider tool>(...)                      code builds /select
step 3  final answer citing the source id

A tool that commits the farmer (a booking) pauses the run instead (pydantic-ai DeferredToolRequests). The reply is
then a code-written confirmation request: the provider's quote + "Reply YES to confirm". The farmer's next message
settles it in code: exactly YES/confirm approves the paused call; anything else denies it and goes to the model as a
normal message. One message only: after that, a booking needs a fresh confirmation.

Follow-ups reuse the session's discovery cache, so the provider tools are
offered from step 1 and the turn takes 2 steps.
"""

from __future__ import annotations

import os

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

import inspect  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402
from collections.abc import Awaitable, Callable  # noqa: E402
from dataclasses import dataclass  # noqa: E402
from datetime import date  # noqa: E402

from jinja2 import Environment, FileSystemLoader, StrictUndefined  # noqa: E402
from pydantic_ai import Agent, DeferredToolRequests, DeferredToolResults, RunContext, ToolDenied  # noqa: E402
from pydantic_ai.messages import (  # noqa: E402
    ModelMessage,
    PartDeltaEvent,
    PartStartEvent,
    TextPartDelta,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)

from . import location, observability, stub_apis  # noqa: E402
from .paths import PROMPTS  # noqa: E402
from . import tools  # noqa: E402
from .network import Network  # noqa: E402
from .registry import CAPABILITIES  # noqa: E402
from .state import Deps, Session, Trace  # noqa: E402

DEFAULT_MODEL = "openai-chat:dss-planner"

CONFIRM_WORDS = {"yes", "confirm"}  # the whole message, case and punctuation ignored
CONFIRM_LINE = "Reply **YES** to confirm, or tell me what to change."
NOT_CONFIRMED = ("Not done: the farmer didn't reply YES to the confirmation request. Their reply is the next message. "
                 "If they changed something or still want to go ahead, call the tool again (a new confirmation request "
                 "goes out). Otherwise answer their message, and say nothing has been booked if they declined.")

_PROMPTS = Environment(loader=FileSystemLoader(PROMPTS), undefined=StrictUndefined, keep_trailing_newline=True)


# --- agent ------------------------------------------------------------------------


def instructions(ctx: RunContext[Deps]) -> str:
    c = ctx.deps.session.context
    near = location.nearest(c["lat"], c["lon"]) if c.get("lat") is not None and c.get("lon") is not None else None
    return _PROMPTS.get_template("system.j2").render(
        capabilities=[*CAPABILITIES.values(), *stub_apis.OPERATIONS.values()], today=date.today().isoformat(), lat=c.get("lat"), lon=c.get("lon"), near=near
    )


def build_agent(model: str | None = None) -> Agent[Deps, str]:
    agent: Agent[Deps, str] = Agent(
        name=observability.ROOT_NAME,
        model=model or os.environ.get("SINGLE_AGENT_MODEL", DEFAULT_MODEL),
        deps_type=Deps,
        output_type=[str, DeferredToolRequests],  # DeferredToolRequests: a commitment waiting for the farmer's YES
        instructions=instructions,
        model_settings={"parallel_tool_calls": True, "temperature": 0},
        retries=2,
    )
    tools.register(agent)
    return agent


# --- one turn -----------------------------------------------------------------------


@dataclass
class TurnResult:
    user: str
    output: str
    trace: Trace
    messages: list[ModelMessage]  # new messages this turn
    steps: int
    latency_ms: float
    input_tokens: int
    output_tokens: int
    retries: int  # invalid tool calls / retry prompts this turn
    error: str | None = None
    trace_url: str | None = None  # Langfuse, when tracing is on
    ttft_ms: float | None = None  # message in -> first answer token out (what the farmer waits for)

    @property
    def tool_calls(self) -> list[ToolCallPart]:
        return [p for m in self.messages if isinstance(m, ModelResponse) for p in m.parts if isinstance(p, ToolCallPart)]


TextSink = Callable[[str], Awaitable[None] | None]


async def run_turn(
    agent: Agent[Deps, str],
    session: Session,
    net: Network,
    user: str,
    label: str = "",
    tags: list[str] | None = None,
    on_text: TextSink | None = None,
) -> TurnResult:
    """One user turn, streamed. `on_text` gets text as the model writes it (for the UI).
    `label` (e.g. "weather-followup turn 2") and `tags` go to the Langfuse trace."""
    trace = Trace()
    deps = Deps(session, net, trace)
    deferred = settle_pending(session, user)
    started = time.perf_counter()
    error, output, messages, usage, url, ttft = None, "", [], None, None, None
    metadata = {"turn": label, **{k: str(v) for k, v in session.context.items()}}
    with observability.turn_span(session.id, user, tags or [], metadata) as span:
        try:
            async with agent.iter(user, deps=deps, message_history=session.history, deferred_tool_results=deferred) as run:
                async for node in run:
                    if Agent.is_model_request_node(node):
                        request_started = time.perf_counter()
                        async with node.stream(run.ctx) as stream:
                            async for event in stream:
                                text = _text_delta(event)
                                if not text:
                                    continue
                                if ttft is None:
                                    ttft = (time.perf_counter() - started) * 1000
                                if on_text is not None:
                                    maybe = on_text(text)
                                    if inspect.isawaitable(maybe):
                                        await maybe
                        trace.step_ms.append((time.perf_counter() - request_started) * 1000)  # one LLM call
                if run.result:
                    output = run.result.output
                    messages = run.result.new_messages()
                    session.history = run.result.all_messages()
                    if isinstance(output, DeferredToolRequests):  # paused: ask the farmer to confirm
                        session.pending_approval = [c.tool_call_id for c in output.approvals]
                        output = confirmation_request(output)
                        ttft = ttft or (time.perf_counter() - started) * 1000
                        if on_text is not None:
                            maybe = on_text(output)
                            if inspect.isawaitable(maybe):
                                await maybe
                usage = run.usage
        except Exception as e:  # keep the REPL/runner alive; show the error in the trace
            error = f"{type(e).__name__}: {str(e)[:500]}"
        if span is not None:
            span.update(
                output=output or error,
                level="ERROR" if error else None,
                metadata={"discover": trace.discover, "sources": trace.sources, "ttft_ms": round(ttft) if ttft else None,
                          "steps": sum(isinstance(m, ModelResponse) for m in messages)},
            )
            if ttft is not None:
                span.score_trace(name="ttft_ms", value=round(ttft))
            url = observability.trace_url()
    return TurnResult(
        user=user,
        output=output,
        trace=trace,
        messages=messages,
        steps=sum(isinstance(m, ModelResponse) for m in messages),
        latency_ms=(time.perf_counter() - started) * 1000,
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
        retries=sum(isinstance(p, RetryPromptPart) for m in messages if isinstance(m, ModelRequest) for p in m.parts),
        error=error,
        trace_url=url,
        ttft_ms=ttft,
    )


def settle_pending(session: Session, user: str) -> DeferredToolResults | None:
    """Paused commitments are valid for this one message: an exact YES approves them, anything else denies them."""
    ids, session.pending_approval = session.pending_approval, []
    if not ids:
        return None
    yes = re.sub(r"[^\w\s]", "", user).strip().lower() in CONFIRM_WORDS
    return DeferredToolResults(approvals={i: True if yes else ToolDenied(NOT_CONFIRMED) for i in ids})


def confirmation_request(requests: DeferredToolRequests) -> str:
    """Written by code from the provider's quote, so the farmer sees exactly what YES will commit."""
    parts = []
    for call in requests.approvals:
        meta = requests.metadata.get(call.tool_call_id, {})
        summary = {k: v for k, v in meta.get("summary", {}).items() if k != "state"}
        lines = [f"- **{_label(k)}:** {_value(v)}" for k, v in summary.items()]
        parts.append(f"Please check this before I go ahead ({meta.get('provider', call.tool_name)}):\n\n" + "\n".join(lines))
    return "\n\n".join(parts) + f"\n\n{CONFIRM_LINE}"


def _label(key: str) -> str:
    """quantityBags -> Quantity bags; totalInr -> Total (INR)."""
    words = re.sub(r"(?<!^)(?=[A-Z])", " ", key).lower().split()
    unit = " (INR)" if words and words[-1] == "inr" else ""
    return " ".join(words[:-1] if unit else words).capitalize() + unit


def _value(value: object) -> str:
    if isinstance(value, str) and value.isupper() and value.isalpha():
        return value.capitalize()  # enum codes: COTTON -> Cotton
    if isinstance(value, float) and value.is_integer():
        return f"{int(value):,}"
    return f"{value:,}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)


def _text_delta(event: object) -> str:
    """The answer text an event adds, if any (tool-call events add none)."""
    if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
        return event.part.content
    if isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
        return event.delta.content_delta
    return ""


def seed_history(turns: list[dict]) -> list[ModelMessage]:
    """`[{user: ...}, {assistant: ...}]` -> pydantic-ai messages (not run)."""
    out: list[ModelMessage] = []
    for t in turns:
        if "user" in t:
            out.append(ModelRequest(parts=[UserPromptPart(t["user"])]))
        else:
            out.append(ModelResponse(parts=[TextPart(t["assistant"])]))
    return out
