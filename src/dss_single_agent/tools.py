"""Every tool the agent can call, in one place. Nothing here knows about any one capability.

    1. discover(capability)          static  — find providers; makes their tools available next step
    2. resolve_location(place)       static  — place name -> lat/lon (hardcoded gazetteer)
    3. <generated provider tools>    dynamic — one per (provider, capability), from the discover response:
                                               description = provider + pack's settable fields + advertised resources
                                               args        = resource_id (enum of advertised ids) + attributes
                                               code        = pack/advertisement checks -> /select -> provider's answer
    4. register(agent)               wires 1–3 onto the agent

The request shape comes from the capability's schema pack (settable fields, types, examples); what a
provider offers comes from its advertisement. An optional skills/<name>.md hint is appended if present.

Generation is deterministic: the same discover response always gives the same tools.
Every tool records what it did in `ctx.deps.trace` for the REPL / scenario runner.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any, Literal

from pydantic_ai import Agent, FunctionToolset, RunContext, Tool

from . import location, stub_apis
from .network import NetworkError
from .registry import CAPABILITIES, Capability, get_path
from .state import Deps, Offer

STATIC_TOOLS = ["discover", "resolve_location"]
MAX_PROVIDERS = 3  # providers kept per capability
MAX_LIST = 25  # list items shown when rendering an advertisement
HIDDEN_KEYS = {"@context", "@type", "languages"}  # boilerplate left out of descriptions and answers

# The model can only pick a registered capability.
CapabilityName = Literal[tuple(CAPABILITIES) + tuple(stub_apis.OPERATIONS)]  # type: ignore[valid-type]



# ═══ 1. discover ═════════════════════════════════════════════════════════════════════


async def discover(ctx: RunContext[Deps], capability: CapabilityName) -> dict:  # type: ignore[valid-type]
    """Find providers on the network for a capability. Makes their tools available from your next step."""
    started = time.perf_counter()
    if capability in stub_apis.OPERATIONS:  # hand-written provider-API tool (stub_apis.py), no network
        return _discover_stub(ctx, capability, started)
    session, cap = ctx.deps.session, CAPABILITIES[capability]

    hit = capability in session.discovered
    if not hit:
        try:
            session.discovered[capability] = _offers(cap, await ctx.deps.net.discover(cap))
        except NetworkError as e:
            result = {"status": "error", "error": str(e)}
            ctx.deps.trace.record(ctx.run_step, "discover", {"capability": capability}, result, started)
            return result
    ctx.deps.trace.discover.append({"capability": capability, "cache_hit": hit})

    offers = session.discovered[capability]
    if offers:
        tools = [{"name": name, "provider": o.provider_name, "resources": len(o.resources)} for name, o in _named({capability: offers})]
        result = {"status": "ok", "capability": capability, "tools": tools, "next": "Call one of these tools next; its description says what it offers."}
    else:
        result = {"status": "no_providers", "capability": capability}
    ctx.deps.trace.record(ctx.run_step, "discover", {"capability": capability}, result, started, capability=capability)
    return result


def _discover_stub(ctx: RunContext[Deps], capability: str, started: float) -> dict:
    op = stub_apis.OPERATIONS[capability]
    hit = capability in ctx.deps.session.apis
    ctx.deps.session.apis.add(capability)
    ctx.deps.trace.discover.append({"capability": capability, "cache_hit": hit})
    result = {"status": "ok", "capability": capability, "tools": [{"name": op.tool_name, "provider": op.provider_name}],
              "next": "Call this tool next; its description says what it needs."}
    ctx.deps.trace.record(ctx.run_step, "discover", {"capability": capability}, result, started, capability=capability)
    return result


def _offers(cap: Capability, catalogs: list[dict]) -> list[Offer]:
    """Per provider, its resources of the capability's @type. Sorted, so the result doesn't depend on response order."""
    offers = []
    for catalog in catalogs:
        resources = [r for r in catalog.get("resources", []) if r.get("resourceAttributes", {}).get("@type") == cap.type]
        if resources:
            offers.append(Offer(cap, catalog, tuple(sorted(resources, key=lambda r: r["id"]))))
    return sorted(offers, key=lambda o: o.provider_id)[:MAX_PROVIDERS]


# ═══ 2. resolve_location ═════════════════════════════════════════════════════════════


async def resolve_location(ctx: RunContext[Deps], place: str) -> dict:
    """Coordinates for a district, town or village. Add ', <state>' to pick among same-named places."""
    started = time.perf_counter()
    result = location.resolve(place)
    ctx.deps.trace.record(ctx.run_step, "resolve_location", {"place": place}, result, started)
    return result


# ═══ 3. generated provider tools ═════════════════════════════════════════════════════


def provider_tools(discovered: dict[str, list[Offer]]) -> list[Tool[Deps]]:
    """One tool per (provider, capability) in the session's discovery cache."""
    return [_make_tool(o, name) for name, o in _named(discovered)]


def _make_tool(offer: Offer, name: str) -> Tool[Deps]:
    async def call(ctx: RunContext[Deps], resource_id: str = "", attributes: dict | None = None) -> dict:
        started = time.perf_counter()
        cap = CAPABILITIES[offer.capability.name]  # current registry entry (hints may be switched off)
        given = {"resource_id": resource_id, "attributes": attributes}
        attributes = {k: v for k, v in (attributes or {}).items() if k != "@type"}
        resource = offer.resource(resource_id) or (offer.resources[0] if len(offer.resources) == 1 else None)

        sent = None
        if resource is None:
            result = {"status": "invalid", "error": f"unknown resource_id {resource_id!r}", "valid": [r["id"] for r in offer.resources]}
        else:
            attributes = _with_identifying_fields(cap, offer, resource, _coerce_shapes(cap, attributes))
            result = _check(cap, resource, attributes)
        if result is None:  # nothing missing or invalid: only now touch the network
            sent = _with_structure(cap, attributes)
            source_id = f"{offer.provider_id}/{resource['id']}"
            try:
                answer = await ctx.deps.net.select(offer.catalog, resource, sent)
                result = {"status": "ok", "source_id": source_id, "provider": offer.provider_name, "answer": _clean(answer)}
                ctx.deps.trace.sources.append(source_id)
            except NetworkError as e:
                result = {"status": "error", "source_id": source_id, "error": str(e),
                          "hint": "The provider rejected the request. Check `attributes` against the tool description."}
        ctx.deps.trace.record(ctx.run_step, name, given, result, started, capability=cap.name, sent=sent)
        return result

    return Tool.from_schema(call, name=name, description=_describe(offer), json_schema=_schema(offer), takes_ctx=True)


def _schema(offer: Offer) -> dict:
    return {
        "type": "object",
        "properties": {
            "resource_id": {"type": "string", "enum": [r["id"] for r in offer.resources], "description": "Which advertised resource to use."},
            "attributes": {
                "type": "object",
                "additionalProperties": True,
                "description": "The request's resourceAttributes (without @type). Leave out anything the farmer hasn't told you.",
            },
        },
        "required": ["resource_id", "attributes"],
    }


def _check(cap: Capability, resource: dict, attributes: dict) -> dict | None:
    """Before any network call, code checks `attributes` against the schema pack and the advertisement:
    - every path must be a field the pack lets a request set (no invented fields)
    - a settable field the resource advertises values for must use one of them (DSS's rule; a field
      that is itself settable, like `topics`, describes the provider's content and isn't a vocabulary)
    """
    settable = cap.pack.settable_paths
    unknown = [p for p in _leaf_paths(attributes) if not any(p == s or p.startswith(s + ".") or p.startswith(s + "[]") for s in settable)]
    if unknown:
        hints = {p: [_shape(s) for s in settable if s.split(".")[0].removesuffix("[]") == p.split(".")[0].removesuffix("[]")] for p in unknown}
        return {"status": "invalid", "error": f"fields the {cap.pack.name} schema doesn't let a request set: {unknown}",
                "did_you_mean": {p: h for p, h in hints.items() if h} or None, "settable": list(settable),
                "fix": "Resend with the value at a settable path, nested as shown; don't drop what the farmer asked for."}

    invalid = []
    advertised = resource["resourceAttributes"]
    for path in _advertised_vocabularies(cap, advertised):
        allowed = {_norm(v) for v in get_path(advertised, path)}
        for value in get_path(attributes, path):
            if _norm(value) not in allowed:
                parent = path.rsplit(".", 1)[0]  # show the advertised objects, e.g. {"code": "24", "name": "Potato"}
                invalid.append({"path": path, "value": value, "reason": "not advertised by this resource",
                                "advertised": get_path(advertised, parent) if parent != path else get_path(advertised, path)})
    if invalid:
        return {"status": "needs_input", "invalid": invalid}
    return None


def _with_structure(cap: Capability, attributes: dict) -> dict:
    """Structural fields come from the pack, as in DSS (core/planner/resource_attributes.py): @context, @type,
    informationMode=OnDemand, subjectCategories. The model's attributes merge on top but can't override them."""
    structural = {"@context": cap.pack.context_uri, "@type": cap.type, "informationMode": "OnDemand"}
    if cap.pack.subject_category:
        structural["subjectCategories"] = [cap.pack.subject_category]
    return {**structural, **{k: v for k, v in attributes.items() if k not in structural}}


def _identifying_paths(cap: Capability, offer: Offer) -> list[str]:
    """Settable scalar fields whose advertised value differs between the provider's resources
    (e.g. market.marketCode when each resource is one market). Choosing a resource_id implies them."""
    if len(offer.resources) < 2:
        return []
    out = []
    for path in cap.pack.settable_paths:
        if "[]" in path:
            continue
        values = [get_path(r["resourceAttributes"], path) for r in offer.resources]
        if all(len(v) == 1 and not isinstance(v[0], (dict, list)) for v in values) and len({json.dumps(v) for v in values}) > 1:
            out.append(path)
    return out


def _coerce_shapes(cap: Capability, attributes: dict) -> dict:
    """Fix one unambiguous slip: a list of bare values where the pack's items take exactly one settable key.
    supportedCommodities: ["23"]  ->  supportedCommodities: [{"code": "23"}]   (only settable key: code)"""
    out = dict(attributes)
    for top, value in attributes.items():
        if not (isinstance(value, list) and value and all(not isinstance(v, (dict, list)) for v in value)):
            continue
        keys = [p.split(".", 1)[1] for p in cap.pack.settable_paths if p.startswith(f"{top}[].") and "." not in p.split(".", 1)[1]]
        if len(keys) == 1:
            out[top] = [{keys[0]: v} for v in value]
    return out


def _with_identifying_fields(cap: Capability, offer: Offer, resource: dict, attributes: dict) -> dict:
    """Choosing a resource_id implies what identifies it. For each identifying field, the whole advertised object
    it sits in (e.g. `market`: code, name, district, state, location) is copied from the chosen resource,
    keeping anything the model set itself."""
    out = json.loads(json.dumps(attributes))
    advertised = resource["resourceAttributes"]
    for top in dict.fromkeys(p.split(".")[0] for p in _identifying_paths(cap, offer)):
        value = advertised.get(top)
        if isinstance(value, dict):
            out[top] = {**value, **(out.get(top) if isinstance(out.get(top), dict) else {})}
        elif top not in out and value is not None:
            out[top] = value
    return out


def _advertised_vocabularies(cap: Capability, advertised: dict) -> list[str]:
    """Settable paths under an advertised *list* of options (e.g. supportedCommodities[].code): DSS's rule.
    Scalars a resource advertises about itself (its validity, history period) aren't choices, so they're
    not constrained; nor is a field that is itself settable (e.g. topics: that's the provider's content)."""
    settable = set(cap.pack.settable_paths)
    out = []
    for p in cap.pack.settable_paths:
        top = p.split(".")[0].removesuffix("[]")
        if top in settable or not isinstance(advertised.get(top), list):
            continue
        if get_path(advertised, p):
            out.append(p)
    return out


def _shape(path: str) -> Any:
    """`supportedCommodities[].code` -> {"supportedCommodities": [{"code": "…"}]}: how a settable path nests."""
    value: Any = "…"
    for part in reversed(path.split(".")):
        value = {part.removesuffix("[]"): [value] if part.endswith("[]") else value}
    return value


def _leaf_paths(value: Any, prefix: str = "") -> list[str]:
    """{"market": {"marketCode": "1"}, "supportedCommodities": [{"code": "2"}]} -> market.marketCode, supportedCommodities[].code.
    A list of scalars is a leaf (topics, coordinates)."""
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in _leaf_paths(v, f"{prefix}.{k}" if prefix else k)]
    if isinstance(value, list) and any(isinstance(v, dict) for v in value):
        return [p for v in value if isinstance(v, dict) for p in _leaf_paths(v, prefix + "[]")]
    return [prefix] if prefix else []


def _norm(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower()
    return json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value


def _named(discovered: dict[str, list[Offer]]) -> list[tuple[str, Offer]]:
    """`agmarknet-mock` + mandi -> `agmarknet_mock_mandi`; unique, ^[a-zA-Z0-9_-]{1,64}$."""
    taken: set[str] = set()
    out = []
    for capability in sorted(discovered):
        for o in discovered[capability]:
            base = re.sub(r"[^a-z0-9]+", "_", f"{o.provider_id}_{capability}".lower()).strip("_")[:60]
            name, n = base, 2
            while name in taken:
                name, n = f"{base}_{n}", n + 1
            taken.add(name)
            out.append((name, o))
    return out


def _describe(offer: Offer) -> str:
    cap = CAPABILITIES[offer.capability.name]
    catalog = offer.catalog.get("descriptor", {})
    lines = [
        f"{offer.provider_name} — {catalog.get('longDesc') or catalog.get('shortDesc') or catalog.get('name', '')}",
        f"Capability: {cap.name} ({cap.summary}). Provider id: {offer.provider_id}.",
        "",
        f"Fields a request may set in `attributes` (schema pack {cap.pack.name}), as the JSON shape to send. "
        "Set only what the farmer's question needs, keeping this nesting exactly:",
    ]
    lines += _templates(cap)
    lines.append("")
    # Attributes every resource advertises identically are shown once; per resource, only what differs.
    attrs = [{k: v for k, v in r.get("resourceAttributes", {}).items() if k not in HIDDEN_KEYS} for r in offer.resources]
    common = {k: v for k, v in attrs[0].items() if len(attrs) > 1 and all(a.get(k) == v for a in attrs[1:])}
    if common:
        lines.append(f"Common to all resources: {_render(common)}")
    identifying = _identifying_paths(cap, offer)
    lines.append("Advertised resources (pick one as resource_id; copy any codes exactly):")
    if identifying:
        tops = ", ".join(dict.fromkeys(p.split(".")[0] for p in identifying))
        lines.append(f"(Choosing a resource_id sets its advertised {tops} for you.)")
    for r, a in zip(offer.resources, attrs):
        desc = r.get("descriptor", {})
        lines.append(f"- {r['id']}: {desc.get('shortDesc') or desc.get('name', '')}")
        lines.append(f"  {_render({k: v for k, v in a.items() if k not in common})}")
    if cap.hint:
        lines += ["", cap.hint]
    return "\n".join(lines)


def _templates(cap: Capability) -> list[str]:
    """Settable paths grouped by top-level field, each rendered as the JSON shape to send:
    supportedCommodities[].code -> "supportedCommodities": [{"code": "…"}]   (code e.g. "ONION")."""
    groups: dict[str, list] = {}
    for f in cap.pack.settable:
        groups.setdefault(f.path.split(".")[0].removesuffix("[]"), []).append(f)
    lines = []
    for top, fields in groups.items():
        shape: dict = {}
        notes = []
        for f in fields:
            leaf = "|".join(f.allowed) if f.allowed else (f"<{f.kind}>" if f.kind and f.kind != "list" else "…")
            _insert(shape, f.path, [leaf] if f.kind == "list" else leaf)
            if f.examples:
                notes.append(f"{f.path.split('.')[-1].removesuffix('[]')} e.g. {', '.join(f.examples)}")
        rendered = json.dumps(shape[top], ensure_ascii=False, separators=(", ", ": "))
        lines.append(f'- "{top}": {rendered}' + (f"   ({'; '.join(notes)})" if notes else ""))
    return lines


def _insert(node: dict, path: str, leaf: Any) -> None:
    """Put `leaf` at a dotted path, creating objects and one-item lists ([]) on the way."""
    parts = path.split(".")
    for i, part in enumerate(parts):
        key, is_list, last = part.removesuffix("[]"), part.endswith("[]"), i == len(parts) - 1
        if last:
            node[key] = [leaf] if is_list and not isinstance(leaf, list) else leaf
            return
        if is_list:
            node = node.setdefault(key, [{}])[0]
        else:
            node = node.setdefault(key, {})


def _render(attrs: dict) -> str:
    """Compact JSON of advertised attributes, long lists shortened. No interpretation."""
    return json.dumps(_shorten(attrs), ensure_ascii=False, separators=(",", ":"))


def _shorten(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _shorten(v) for k, v in value.items()}
    if isinstance(value, list):
        items = [_shorten(v) for v in value[:MAX_LIST]]
        return items + [f"… {len(value) - MAX_LIST} more"] if len(value) > MAX_LIST else items
    return value


def _clean(answer: dict | list[dict]) -> dict | list[dict]:
    if isinstance(answer, list):
        return [_clean(a) for a in answer]
    return {k: v for k, v in answer.items() if k not in HIDDEN_KEYS}


# ═══ 4. registration ═════════════════════════════════════════════════════════════════


def register(agent: Agent[Deps, str]) -> None:
    agent.tool(discover)
    agent.tool(resolve_location)

    @agent.toolset  # re-evaluated every step, so tools appear the step after discover
    def _provider_toolset(ctx: RunContext[Deps]) -> FunctionToolset[Deps]:
        tools = provider_tools(ctx.deps.session.discovered)
        tools += [stub_apis.make_tool(stub_apis.OPERATIONS[c]) for c in sorted(ctx.deps.session.apis)]
        ctx.deps.trace.offered[ctx.run_step] = STATIC_TOOLS + [t.name for t in tools]
        return FunctionToolset(tools)
