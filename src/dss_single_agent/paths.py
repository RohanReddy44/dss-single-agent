"""Where the non-Python files live: the project root, outside src/."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config"  # capabilities.yaml, gazetteer.yaml
PROMPTS = ROOT / "prompts"  # *.j2
SKILLS = ROOT / "skills"  # <capability>.md
SCENARIOS = ROOT / "scenarios.yaml"
REPORTS = ROOT / "reports"
ENV_FILE = ROOT / ".env"
