You're picking up an experiment: building a **single-agent** alternative to the DSS (Decision Support System) multi-stage pipeline, and finding out how it performs.

## Read first
1. `docs/experiment-brief.md` in this folder (`../dss-single-agent`). It's the full brief: why, design, `SchemaPack`, tool generation, missing-input handling, the scenario runner, evals, plan and success signals. Follow it.
2. The DSS mock network you'll test against: `../decision-support-system/tools/mock_network/` (`app.py`, `matching.py`, `responses/*_discover.json`), plus `benchmarks/questions.toml` in the same repo, which defines what the mock can answer.

## Setup that already exists
- A uv project at `../dss-single-agent`, Python 3.14 (`.python-version`), with a git repo initialised by `uv init`.
- Installed: `pydantic-ai` 2.74.0, `httpx`, `pyyaml`, `python-dotenv`. Add anything else you need with `uv add`.
- Confirmed present in this pydantic-ai version: `Tool.from_schema`, `pydantic_ai.toolsets.DynamicToolset` / `FunctionToolset`, and the `@agent.toolset` decorator. Check signatures in `.venv` before using them.

## Ground rules
- **Standalone:** don't import anything from the DSS package (`src/dss`). Only *run* DSS's mock network as a separate process:
  `cd ../decision-support-system && uv run python -m tools.mock_network --port 8078`
- **Don't modify the DSS repo.** Read it for reference only.
- **Hardcode schema packs** as `SchemaPack` objects (weather first). Don't fetch or parse schema packs from GitHub.
- **Flow:**
  - step 1: the agent calls `discover(capability=…)` (a `Literal` enum built from the registered packs) and, only if coordinates aren't already known, `resolve_location`, in parallel
  - then code turns the discovered resources into typed tools via `Tool.from_schema`, exposed only from the next step
  - step 2: the agent calls a generated tool, and code builds the Beckn `/select` envelope
  - step 3: the final answer, citing the source
- **Missing inputs:** fields the farmer must supply are optional in the generated tool. Code returns `needs_input` / `ambiguous` instead of calling the network (brief section 4.6), so the model never has to make up values.
- **Build `run.py` (REPL) and `run_scenarios.py` + `scenarios.yaml` alongside the agent** (brief sections 4.7–4.8), so the user can watch every step with one command and never has to write Python to try the agent.
- **LLM access:** ask the user which model and provider to use and how credentials are supplied. Create a `.env.example` listing the variables. Never read, print or commit real secrets. Add `.env` and `reports/` to `.gitignore`.
- Keep the code small and readable. This is an experiment, not production.

## Plan and checkpoints
Follow brief section 6:
1. Start the mock and check `/discover` and `/select` by hand for weather.
2. `packs.py` + `network.py`, plus a script that runs discover → select without an LLM.
3. `toolgen.py` + `agent.py` for weather end to end, plus `run.py` and `run_scenarios.py` with the weather scenarios.

**Stop after step 3 and report:**
- what you built (files, a short description of each)
- the full output of `uv run python run_scenarios.py --only weather`
- whether `Tool.from_schema` + dynamic toolsets worked cleanly, and any surprises in the pydantic-ai 2.x API
- step counts, latency and tokens per turn
- open questions and your proposal for the next steps (mandi with enum-constrained tools, advisory, slot-filling test pack)

Don't make any git commits, and don't push. Leave all changes uncommitted.
