"""Hand-written provider-API tools, standing in for ones that will be generated at runtime.

A provider will publish its API (OpenAPI at `schema_api_url`, docs/design-generic-packs-and-workflows.md §4–5),
and the agent will turn each operation into a tool:
    name         <provider>_<operationId>
    description  the operation's summary + description
    inputs       the request schema, every field optional to the model (code decides what's missing, from `required`)
    on call      checks (required → needs_input · enum/pattern/format → needs_input · grounding) → action → result
    commitments  an operation that commits the farmer (books, pays; Beckn `confirm`) gets a quote, then pauses the
                 run (pydantic-ai `ApprovalRequired`). The agent shows the quote with "Reply YES to confirm", and
                 only the farmer's very next message, if it is exactly YES/confirm, approves that paused call
                 (agent.run_turn). The model can't approve anything itself.

Until then, `ApiOperation` below is that operation written by hand, and `make_tool` is the part the generator
will do. The answer comes from a local stub (`handler`) instead of the network.

Today: fertiliser booking (multi-field form for slot-filling tests).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from pydantic_ai import ApprovalRequired, RunContext, Tool
from pydantic_ai.messages import ModelRequest, UserPromptPart

from . import location
from .state import Deps


@dataclass(frozen=True)
class ApiOperation:
    capability: str  # what the agent passes to discover()
    summary: str  # one line for the system prompt
    provider_id: str
    provider_name: str
    operation_id: str
    description: str
    schema: dict  # JSON Schema of the request body, with `required`
    handler: Callable[[dict, bool], dict]  # the stubbed provider: (request, commit) → quote (commit=False) or result
    needs_confirmation: bool = False  # commits the farmer: quote, pause, commit only after their YES

    @property
    def tool_name(self) -> str:
        return re.sub(r"[^a-z0-9]+", "_", f"{self.provider_id}_{self.operation_id}".lower()).strip("_")[:64]

    # Lets the system prompt list it alongside schema-pack capabilities.
    @property
    def name(self) -> str:
        return self.capability

    needs_location = False


# ═══ generic part: operation → tool (what the runtime generator will do) ════════════


def make_tool(op: ApiOperation) -> Tool[Deps]:
    model_schema = {k: v for k, v in op.schema.items() if k != "required"}  # all optional to the model

    async def call(ctx: RunContext[Deps], **args: Any) -> dict:
        started = time.perf_counter()
        given = {k: v for k, v in args.items() if v not in (None, "", [])}
        result, committed = _check(op, given, _user_text(ctx)), False
        if result is None and op.needs_confirmation and not ctx.tool_call_approved:
            quote = op.handler(given, False)
            if quote.get("status") == "ok":  # valid and priced: pause for the farmer's YES
                result = {"status": "needs_confirmation", "summary": quote["answer"]}
                ctx.deps.trace.record(ctx.run_step, op.tool_name, args, result, started, capability=op.capability)
                raise ApprovalRequired(metadata={"tool": op.tool_name, "provider": op.provider_name, "summary": quote["answer"]})
            result = quote
        elif result is None:
            result, committed = op.handler(given, True), True
        if committed and result.get("status") == "ok":
            result = {**result, "source_id": f"{op.provider_id}/{op.operation_id}", "provider": op.provider_name}
            ctx.deps.trace.sources.append(result["source_id"])
        ctx.deps.trace.record(ctx.run_step, op.tool_name, args, result, started, capability=op.capability,
                              sent=given if committed and result.get("status") == "ok" else None)
        return result

    return Tool.from_schema(call, name=op.tool_name, description=f"{op.provider_name}. {op.description}",
                            json_schema=model_schema, takes_ctx=True)


def _check(op: ApiOperation, given: dict, user_text: str) -> dict | None:
    props, required = op.schema["properties"], op.schema.get("required", [])
    unknown = [k for k in given if k not in props]
    if unknown:
        return {"status": "invalid", "error": f"unknown fields {unknown}", "fields": list(props)}

    invalid = []
    for name, value in given.items():
        if problem := _validate(props[name], value):
            invalid.append({"field": name, "value": value, "reason": problem, **_allowed(props[name])})
        elif _sensitive(props[name]) and not _grounded(value, user_text):
            invalid.append({"field": name, "value": value, "reason": "the farmer hasn't said this; ask them, never guess it"})
    missing = [{"field": f, "ask": props[f].get("description", f)} for f in required if f not in given]
    if missing or invalid:
        return {"status": "needs_input", "missing": missing, "invalid": invalid,
                "have": {k: v for k, v in given.items() if k not in {i["field"] for i in invalid}}}
    return None


def _validate(prop: dict, value: Any) -> str | None:
    kind = prop.get("type")
    if "enum" in prop and value not in prop["enum"]:
        return "not one of the allowed values"
    if kind == "integer":
        if not isinstance(value, int) or isinstance(value, bool):
            return "must be a whole number"
        if "minimum" in prop and value < prop["minimum"]:
            return f"must be at least {prop['minimum']}"
        if "maximum" in prop and value > prop["maximum"]:
            return f"must be at most {prop['maximum']}"
    if kind == "string":
        if not isinstance(value, str):
            return "must be text"
        if "pattern" in prop and not re.fullmatch(prop["pattern"], value):
            return f"doesn't match the format {prop['pattern']}"
        if prop.get("format") == "date":
            try:
                date.fromisoformat(value)
            except ValueError:
                return "must be a date as YYYY-MM-DD"
    return None


def _allowed(prop: dict) -> dict:
    if "enum" in prop:
        return {"allowed": prop["enum"]}
    return {k: prop[k] for k in ("minimum", "maximum", "pattern", "format") if k in prop}


def _sensitive(prop: dict) -> bool:
    """IDs and secrets (writeOnly) must come from the farmer verbatim: the grounding check (design §5.3)."""
    return bool(prop.get("writeOnly"))


def _grounded(value: Any, user_text: str) -> bool:
    squash = lambda s: re.sub(r"[\s-]", "", str(s)).lower()  # noqa: E731
    return squash(value) in squash(user_text)


def _user_text(ctx: RunContext[Deps]) -> str:
    """Everything the farmer has typed in this session (history + this turn)."""
    return "\n".join(
        p.content for m in ctx.messages if isinstance(m, ModelRequest)
        for p in m.parts if isinstance(p, UserPromptPart) and isinstance(p.content, str)
    )


# ═══ fertiliser booking (the operation a provider would publish) ═════════════════════

CROPS = ["WHEAT", "PADDY", "MAIZE", "COTTON", "SOYBEAN", "SUGARCANE", "TOMATO", "ONION", "POTATO", "GRAM"]
FERTILISERS = {
    "UREA": ("Urea (46% N)", 266.5),
    "DAP": ("DAP, di-ammonium phosphate (18-46-0)", 1350.0),
    "MOP": ("MOP, muriate of potash (0-0-60)", 1700.0),
    "NPK_10_26_26": ("NPK complex 10-26-26", 1470.0),
    "SSP": ("SSP, single super phosphate (16% P2O5)", 450.0),
}
MAX_DAYS_AHEAD = 30


def _book_fertiliser(req: dict, commit: bool) -> dict:
    """Stubbed provider: what a booking desk might check itself and return. commit=False → a quote."""
    place = location.resolve(req["deliveryPlace"])
    if place["status"] == "ambiguous":
        return {"status": "needs_input", "invalid": [{"field": "deliveryPlace", "value": req["deliveryPlace"],
                "reason": "several places match", "candidates": place["candidates"]}]}
    if place["status"] == "unknown":
        return {"status": "needs_input", "invalid": [{"field": "deliveryPlace", "value": req["deliveryPlace"],
                "reason": "no depot serves this place; ask for the nearest district or town"}]}
    day = date.fromisoformat(req["deliveryDate"])
    if not date.today() + timedelta(days=1) <= day <= date.today() + timedelta(days=MAX_DAYS_AHEAD):
        return {"status": "needs_input", "invalid": [{"field": "deliveryDate", "value": req["deliveryDate"],
                "reason": f"deliveries are booked from tomorrow up to {MAX_DAYS_AHEAD} days ahead"}]}
    name, price = FERTILISERS[req["fertiliser"]]
    ref = hashlib.sha1(json.dumps(req, sort_keys=True).encode()).hexdigest()[:6].upper()
    booking = {"bookingId": f"FB-{ref}", "state": "CONFIRMED"} if commit else {"state": "QUOTE"}
    return {"status": "ok", "answer": {
        **booking,
        "crop": req["crop"], "fertiliser": name, "quantityBags": req["quantityBags"], "bagKg": 45 if req["fertiliser"] == "UREA" else 50,
        "pricePerBagInr": price, "totalInr": round(price * req["quantityBags"], 2),
        "deliveryPlace": place["place"], "deliveryDate": req["deliveryDate"],
        "payment": "cash on delivery", **({"farmerId": req["farmerId"]} if "farmerId" in req else {}),
    }}


FERTILISER_BOOKING = ApiOperation(
    capability="fertiliser_booking",
    summary="book a delivery of fertiliser (urea, DAP, MOP, NPK, SSP) to the farmer's village",
    provider_id="krishi-inputs-stub",
    provider_name="Krishi Inputs (stub)",
    operation_id="book_fertiliser",
    description=(
        "Book fertiliser bags for delivery. Needs the crop, the fertiliser, how many bags, the delivery village or "
        "town, and the delivery date (tomorrow up to 30 days ahead). The farmer ID is optional. "
        "Send what the farmer has told you and leave the rest out; the result says what is still missing."
    ),
    schema={
        "type": "object",
        "properties": {
            "crop": {"type": "string", "enum": CROPS, "description": "Which crop the fertiliser is for"},
            "fertiliser": {"type": "string", "enum": list(FERTILISERS),
                           "description": "Which fertiliser: " + "; ".join(f"{k} = {v[0]}" for k, v in FERTILISERS.items())},
            "quantityBags": {"type": "integer", "minimum": 1, "maximum": 20, "description": "How many bags (1-20)"},
            "deliveryPlace": {"type": "string", "description": "Village or town to deliver to; add ', <state>' if the name is shared"},
            "deliveryDate": {"type": "string", "format": "date", "description": "Delivery date, YYYY-MM-DD"},
            "farmerId": {"type": "string", "pattern": "^[A-Z]{2}[0-9]{8}$", "writeOnly": True,
                         "description": "Farmer registration ID, two letters and eight digits (optional)"},
        },
        "required": ["crop", "fertiliser", "quantityBags", "deliveryPlace", "deliveryDate"],
    },
    handler=_book_fertiliser,
    needs_confirmation=True,
)

OPERATIONS: dict[str, ApiOperation] = {op.capability: op for op in [FERTILISER_BOOKING]}
