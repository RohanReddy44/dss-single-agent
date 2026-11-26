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

### Prerequisites

- [uv](https://docs.astral.sh/uv/) (Python 3.14 is pinned in `.python-version`; uv installs it)
- An OpenAI-compatible LLM gateway and key (the shared dev LiteLLM, or the local DSS gateway)
- A network to call: the DSS mock (a sibling checkout `../decision-support-system`), or the real network
  through a kubectl port-forward

### 1. Install and configure

```bash
uv sync
cp .env.example .env      # then fill in OPENAI_BASE_URL, OPENAI_API_KEY, SINGLE_AGENT_MODEL
```

`.env.example` explains every variable. Variables already set in your shell win over `.env`.

### 2. Start a network

**Mock network** (default, `NETWORK_BASE_URL=http://127.0.0.1:8078`), from the DSS repo. Use `--no-sync`:
a plain `uv run` there hangs syncing the spacy model.
```bash
cd ../decision-support-system && uv run --no-sync python -m tools.mock_network --port 8078
```

**Real network**: port-forward the network adapter (needs access to the dev Kubernetes cluster; ask the team for the namespace and pod),
then point the agent at it, either in `.env` or per command:
```bash
kubectl port-forward -n <namespace> <network-adapter-pod> 9000:<adapter-port>

NETWORK_BASE_URL=http://127.0.0.1:9000/consumer NETWORK_SENDER_ID=network-host.example \
NETWORK_HOST_ID=network-host.example uv run agent-ui
```

The fertiliser booking is a local stub (`stub_apis.py`) and works with either network. Weather, mandi and
advisory go to the network.

### 3. Use it

```bash
uv run agent-ui                                   # browser chat with per-turn trace, http://localhost:8501
uv run agent-repl                                 # terminal REPL; --lat/--lon, --model, --no-skills; /reset /history /quit
uv run agent-scenarios --only weather             # scenarios by id or tag; --quiet, --repeat N, --model, --no-skills
uv run agent-smoke mandi                          # print a generated tool from a live discover, no LLM
uv run agent-smoke weather '{"location":{"geo":{"type":"Point","coordinates":[77.05,20.74]}}}'
uv run agent-compare --only q-                    # DSS vs single agent (needs DSS running at --dss, default :8077)
```

Things to try in the UI or REPL:
- "Will it rain in Patna tomorrow?" · "Onion price in Pune mandi?" · "How do I control whitefly?"
- **Booking with confirmation:** "Book 4 bags of DAP for maize, deliver to Akola tomorrow". The agent asks for
  anything missing, then shows a quote. Only a reply of exactly **YES** (or `confirm`, or the YES button in the
  UI) books it; see [docs/confirmation-and-deferred-tools.md](docs/confirmation-and-deferred-tools.md).

Each scenario run writes `reports/<timestamp>.json` and `.md` (git-ignored). With Langfuse keys set, every turn
is traced as `dss-single-agent` (environment `single-agent`). The dev gateway is shared: run a few scenarios
(`--only <ids or tags>`) rather than the whole set.

### Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Mock network not reachable at …` | start the mock (step 2), or set `NETWORK_BASE_URL` to the network you use |
| `/discover 404` | something else is on that port (`lsof -nP -iTCP:8078 -sTCP:LISTEN`); start the mock on a free port and set `NETWORK_BASE_URL` |
| `uv run` in the DSS repo hangs | use `uv run --no-sync` |
| 400 mentioning `additional_tools` | model id uses `openai:`; use `openai-chat:<model>` |
| tool calls rejected by the model | `qwen3.5-27b` on the dev gateway has tool calling off; use `gemma-4-31b-it` |
| `kubectl` fails with `AssumeRole … AccessDenied` | refresh your cloud credentials for the dev cluster |
| real network: Agmarknet 502/403, weather `/select 502` | provider-side; retry later |

## Layout

- **`src/dss_single_agent/`** is the core agent: prompt, tools, network client, state, tracing. It imports nothing
  from `apps/` and has no UI or CLI code, so another front end (an API, a chat channel) can call `run_turn` directly.
- **`apps/`** holds the entry points around it: UI, REPL, scenario runner, smoke test, DSS comparison.

| Path | What |
|---|---|
| `config/capabilities.yaml` | capability name → schema pack + one-line summary (the only per-capability data) |
| `config/gazetteer.yaml` | `resolve_location` places |
| `schema-packs/` | vendored schema packs (copied from DSS `var/schema-packs`): settable fields, types, examples, "needs location" |
| `skills/` | optional free-text hints for provider quirks a pack can't express (now only `mandi.md`: validity window) |
| `prompts/system.j2` | system prompt |
| `scenarios.yaml` | the eval set (58 scenarios, incl. the 30 DSS benchmark questions and 12 fertiliser booking ones) |
| `src/dss_single_agent/tools.py` | **all tools**: `discover`, `resolve_location`, generated provider tools, registration |
| `src/dss_single_agent/schema_pack.py` | deterministic pack reader (profile.json, attributes.yaml, examples) |
| `src/dss_single_agent/registry.py` | capabilities = config + pack (+ optional hint) |
| `src/dss_single_agent/stub_apis.py` | hand-written provider-API tools with a local stub provider (fertiliser booking) |
| `src/dss_single_agent/agent.py` | agent, prompt rendering, one turn (`run_turn`), booking confirmation |
| `src/dss_single_agent/state.py` | session (history, discovery cache, pending confirmation), per-turn trace |
| `src/dss_single_agent/network.py` | Beckn `/discover` + `/select` envelopes and client |
| `src/dss_single_agent/observability.py` | Langfuse (OpenTelemetry) tracing |
| `src/dss_single_agent/{location,paths}.py` | gazetteer lookup; where config, prompts and `.env` live |
| `apps/{ui,repl,scenarios,smoke,compare}.py` | entry points around the core (console scripts `agent-*`) |
| `apps/show.py` | trace printer and scenario `expect` checks, shared by the entry points |
