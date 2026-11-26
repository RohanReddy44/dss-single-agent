"""Deterministic reading of a schema pack (schema-packs/<Type>/v0.1/). No capability-specific code.

What the agent gets from a pack:
- type, context_uri    attributes.yaml  x-jsonld of the pack's schema
- settable fields      profile.json     filterable_paths, minus arrays whose items require siblings
                                         (answer-only fields such as WeatherObservation.parameters[])
- needs_location       profile.json     an indexable path has a `location` segment
- field hints          attributes.yaml  (list) / (date) / allowed values, following local $refs
- examples             examples/*.json  a sample value for each settable field

Same rules as DSS's planner (`parse_domain_schema`, `pack_needs_place`, `describe_capability`).
External $refs (https://schema.beckn.io/...) are not followed: nothing is fetched.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml

from .paths import ROOT

PACKS_DIR = ROOT / "schema-packs"
_PREFIX = "beckn:resourceAttributes."


@dataclass(frozen=True)
class FieldHint:
    path: str
    kind: str = ""  # "list", "date", "date-time", "duration", ... ("" = plain)
    allowed: tuple[str, ...] = ()  # the pack's fixed values, if any
    examples: tuple[str, ...] = ()  # compact JSON of sample values from examples/


@dataclass(frozen=True)
class Pack:
    name: str  # "MandiPrice/v0.1"
    type: str
    context_uri: str
    settable: tuple[FieldHint, ...]
    needs_location: bool
    subject_category: str = ""  # for discover's subjectCategories filter
    result_fields: tuple[str, ...] = field(default=())

    @property
    def settable_paths(self) -> tuple[str, ...]:
        return tuple(f.path for f in self.settable)


@cache
def load_pack(name: str) -> Pack:
    """`name` is "<Type>/<version>", e.g. "MandiPrice/v0.1"."""
    folder = PACKS_DIR / name
    profile = json.loads((folder / "profile.json").read_text(encoding="utf-8"))
    attributes_file = folder / "attributes.yaml"
    document = _yaml(attributes_file)
    type_name = name.split("/")[0]
    schema = document["components"]["schemas"][type_name]
    jsonld = schema.get("x-jsonld", {})

    answer_only = _items_requiring_siblings(document)
    filterable = [p.removeprefix(_PREFIX) for p in profile.get("filterable_paths", [])]
    filterable = [p for p in filterable if p.split("[]")[0].split(".")[0] not in answer_only]
    examples = _example_docs(folder)

    hints = []
    for path in filterable:
        node = _node_at(schema, attributes_file, path)
        hints.append(FieldHint(path, _kind(node, path), _allowed(node), _examples(examples, path)))

    indexable = [p.removeprefix(_PREFIX) for p in profile.get("indexable_paths", [])]
    return Pack(
        name=name,
        type=jsonld.get("@type", f"openagrinet:{type_name}"),
        context_uri=jsonld.get("@context", ""),
        settable=tuple(hints),
        needs_location=any("location" in p.replace("[]", "").split(".") for p in indexable),
        subject_category=_subject_category(schema, attributes_file, examples),
        result_fields=tuple(profile.get("result_fields", [])),
    )


# --- attributes.yaml ------------------------------------------------------------------


@cache
def _yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _items_requiring_siblings(document: Any) -> set[str]:
    """Array fields whose item schema has its own `required` list (DSS's rule): naming one field of
    such an item isn't a filter, it's an answer shape (WeatherObservation.parameters)."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, dict) and value.get("type") == "array" and isinstance(value.get("items"), dict) and value["items"].get("required"):
                    found.add(key)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(document)
    return found


def _resolve(node: Any, base: Path) -> tuple[Any, Path]:
    """Follow a local $ref ("#/..." or "../../X/v0.1/attributes.yaml#/..."). External refs stay unresolved."""
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"]
        if ref.startswith("http"):
            return {}, base
        file_part, _, pointer = ref.partition("#")
        target = (base.parent / file_part).resolve() if file_part else base
        doc = _yaml(target)
        for part in [p for p in pointer.split("/") if p]:
            doc = doc.get(part, {}) if isinstance(doc, dict) else {}
        node, base = doc, target
    return node, base


def _merged(node: Any, base: Path) -> list[tuple[dict, Path]]:
    """The node plus everything it pulls in through allOf / anyOf / oneOf, resolved."""
    node, base = _resolve(node, base)
    if not isinstance(node, dict):
        return []
    out = [(node, base)]
    for key in ("allOf", "anyOf", "oneOf"):
        for sub in node.get(key, []):
            out.extend(_merged(sub, base))
    return out


def _node_at(schema: dict, base: Path, path: str) -> list[dict]:
    """Every schema fragment that describes `path` (dotted, `[]` = array items)."""
    current = _merged(schema, base)
    for part in path.split("."):
        is_list = part.endswith("[]")
        key = part.removesuffix("[]")
        nxt = []
        for node, b in current:
            prop = node.get("properties", {}).get(key)
            if prop is not None:
                nxt.extend(_merged(prop, b))
        if is_list:
            nxt = [m for node, b in nxt if "items" in node for m in _merged(node["items"], b)] + nxt
        current = nxt
    return [n for n, _ in current]


def _kind(nodes: list[dict], path: str) -> str:
    if any(n.get("type") == "array" for n in nodes) and not path.endswith("[]") and "[]." not in path:
        return "list"
    for n in nodes:
        if n.get("format"):
            return n["format"]
    return ""


def _allowed(nodes: list[dict]) -> tuple[str, ...]:
    for n in nodes:
        values = n.get("enum") or (n.get("items") or {}).get("enum") if isinstance(n.get("items"), dict) else n.get("enum")
        if values:
            return tuple(str(v) for v in values)
    return ()


def _subject_category(schema: dict, base: Path, examples: list[dict]) -> str:
    """The `subjectCategories` value the pack pins (`contains: {const: ...}`), else the examples' first one."""
    for node in _node_at(schema, base, "subjectCategories"):
        const = (node.get("contains") or {}).get("const")
        if const:
            return const
    for d in examples:
        if d.get("subjectCategories"):
            return d["subjectCategories"][0]
    return ""


# --- examples -------------------------------------------------------------------------


def _example_docs(folder: Path) -> list[dict]:
    docs = []
    for f in sorted((folder / "examples").glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        docs.append(d.get("resourceAttributes") or d.get("beckn:resourceAttributes") or d)
    return docs


def _examples(docs: list[dict], path: str, limit: int = 2) -> tuple[str, ...]:
    seen: list[str] = []
    for d in docs:
        for value in get_path(d, path):
            text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if len(text) <= 90 and text not in seen:
                seen.append(text)
            if len(seen) >= limit:
                return tuple(seen)
    return tuple(seen)


def get_path(obj: Any, path: str) -> list[Any]:
    """Every value at `path`. `a.b[].c` fans out over the list at a.b. Missing -> []."""
    values = [obj]
    for part in path.split("."):
        fan = part.endswith("[]")
        key = part.removesuffix("[]")
        nxt = []
        for v in values:
            if isinstance(v, dict) and key in v:
                child = v[key]
                if fan:
                    nxt.extend(child if isinstance(child, list) else [child])
                else:
                    nxt.append(child)
        values = nxt
    return values
