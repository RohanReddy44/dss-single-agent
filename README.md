# dss-single-agent

Experiment: a single pydantic-ai agent that talks to the OAN (Beckn) network directly via
discover → generated tools → select, compared with the DSS multi-stage pipeline.
No capability-specific code: tools are generated from the discover response (advertisements) and the
capability's schema pack.

- Architecture (how it works, vs DSS): [docs/architecture.md](docs/architecture.md)
- Results (time to first token and answers vs DSS): [docs/comparison-dss-vs-single-agent.md](docs/comparison-dss-vs-single-agent.md)
- Design proposal (generic packs, provider APIs, workflows, skills): [docs/design-generic-packs-and-workflows.md](docs/design-generic-packs-and-workflows.md)
- Confirming bookings (deferred tools, the YES rule): [docs/confirmation-and-deferred-tools.md](docs/confirmation-and-deferred-tools.md)
- Brief: [docs/experiment-brief.md](docs/experiment-brief.md)
- Handoff prompt for the implementing session: [HANDOFF_PROMPT.md](HANDOFF_PROMPT.md)

## Run

1. Mock network (from the DSS repo; `--no-sync`, because a plain `uv run` hangs syncing the spacy model):
   ```bash
   cd ../decision-support-system && uv run --no-sync python -m tools.mock_network --port 8078
   ```
2. `cp .env.example .env` and fill it in: LLM gateway (`OPENAI_BASE_URL`, `OPENAI_API_KEY`,
   `SINGLE_AGENT_MODEL=openai-chat:<model>`), optional Langfuse keys.
3. Try it:
   ```bash
   uv run agent-ui                                   # browser chat with per-turn trace, http://localhost:8501
   uv run agent-repl                                 # terminal REPL; --lat/--lon, --model; /reset /history /quit
   uv run agent-scenarios --only weather             # scenarios by id or tag; --quiet, --repeat N, --model, --no-skills
   uv run agent-smoke mandi                          # print a generated tool from a live discover, no LLM
   uv run agent-smoke weather '{"location":{"geo":{"type":"Point","coordinates":[77.05,20.74]}}}'
   ```
   Each scenario run writes `reports/<timestamp>.json` and `.md`. With Langfuse keys set, every turn is
   traced as `dss-single-agent` (environment `single-agent`).

## Layout

| Path | What |
|---|---|
| `config/capabilities.yaml` | capability name → schema pack + one-line summary (the only per-capability data) |
| `config/gazetteer.yaml` | `resolve_location` places |
| `schema-packs/` | vendored schema packs (copied from DSS `var/schema-packs`): settable fields, types, examples, "needs location" |
| `skills/` | optional free-text hints per capability (none needed now) |
| `prompts/system.j2` | system prompt |
| `scenarios.yaml` | the eval set (45 scenarios, incl. the 30 DSS benchmark questions) |
| `src/dss_single_agent/tools.py` | **all tools**: `discover`, `resolve_location`, generated provider tools, registration |
| `src/dss_single_agent/schema_pack.py` | deterministic pack reader (profile.json, attributes.yaml, examples) |
| `src/dss_single_agent/registry.py` | capabilities = config + pack (+ optional hint) |
| `src/dss_single_agent/agent.py` | agent, prompt rendering, one turn (`run_turn`) |
| `src/dss_single_agent/state.py` | session (history, discovery cache), per-turn trace |
| `src/dss_single_agent/network.py` | Beckn `/discover` + `/select` envelopes and client |
| `src/dss_single_agent/observability.py` | Langfuse (OpenTelemetry) tracing |
| `src/dss_single_agent/{ui,repl,scenarios,smoke}.py` | entry points |
