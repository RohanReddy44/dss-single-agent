"""Loads config/capabilities.yaml; each capability's details come from its schema pack.

No capability-specific code lives here or anywhere else. `skills/<name>.md`, if present, is
optional free text appended to the generated tool's description.

Paths are dotted; `[]` fans out over a list: `supportedCommodities[].code`.
"""

from __future__ import annotations

from dataclasses import dataclass
import yaml

from .paths import CONFIG, SKILLS
from .schema_pack import Pack, get_path, load_pack  # noqa: F401  (get_path re-exported)


@dataclass(frozen=True)
class Capability:
    name: str
    summary: str
    pack: Pack
    hint: str = ""  # optional skills/<name>.md

    @property
    def type(self) -> str:
        return self.pack.type

    @property
    def needs_location(self) -> bool:
        return self.pack.needs_location

    @property
    def schema_context(self) -> str:
        return f"{self.pack.context_uri}#{self.pack.type}"


def load(hints: bool = True) -> dict[str, Capability]:
    rows = yaml.safe_load((CONFIG / "capabilities.yaml").read_text(encoding="utf-8"))["capabilities"]
    out = {}
    for row in rows:
        hint_file = SKILLS / f"{row['name']}.md"
        hint = hint_file.read_text(encoding="utf-8").strip() if hints and hint_file.exists() else ""
        out[row["name"]] = Capability(row["name"], row["summary"], load_pack(row["pack"]), hint)
    return out


CAPABILITIES: dict[str, Capability] = load()


def use_skills(on: bool) -> None:
    """Switch the optional skills/<name>.md hints on/off in place (`--no-skills`)."""
    CAPABILITIES.update(load(hints=on))
