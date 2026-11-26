# Experiment: a single-agent DSS

**Status:** Working brief for an experiment session.
**Where:** this standalone uv project, `../dss-single-agent`
(Python 3.14). It reuses DSS's mock network (`tools/mock_network`, started from
`../decision-support-system`) and nothing else from DSS.
**Installed:** `pydantic-ai` 2.74.0, `httpx`, `pyyaml`, `python-dotenv`. Add anything else with `uv add`.
`Tool.from_schema`, `DynamicToolset` and the `@agent.toolset` decorator are confirmed present in this version.
**Related:** `../bharat-oan-api/docs/dss-migration-decisions.md`, `../bharat-oan-api/docs/agent-runtime.md`.

---

## 1. Why

DSS answers every turn with a fixed pipeline: **intent → discovery → planner → composer**. It was
built without evals and never compared to the simplest option, which is one agent loop with tools.

Problems seen with the pipeline:
- **Intent runs on every turn**, then the planner has to re-interpret that intent before calling
  `select`. Two models interpret the same request.
- **The planner works from intent's "asks", not the conversation.** It can't recover from a misread
  intent or use the history for follow-ups ("and for tomorrow?", "no, I meant Gaya").
- **Discovery repeats** even when the last turn already discovered the same capability.
- Each handoff loses information. Edge cases get patched with deterministic code or prompt tuning.
- The stages run one after another, so latency adds up.

bharat-oan-api (bh-oan) has run in production for a long time as **one agent loop + tools**, and
it's fast.

**Question:** with the same network (discover/select) and hardcoded capability knowledge, how does a
single agent loop compare on quality, latency and robustness?

## 2. Scope (v0)

**In:**
- A new folder with its own small codebase. No imports from `src/dss`.
- **Hardcoded schema packs:** one `SchemaPack` class, one object per known capability.
  No fetching or parsing of packs from GitHub.
- DSS's mock network for `/discover` and `/select`.
- Capabilities: **weather** first, then **mandi** and **advisory** (all three exist in the mock).
- A simple CLI / script runner for single- and multi-turn conversations, plus Langfuse or plain JSON traces.

**Out (for now):**
- the `/v1/turns` HTTP contract, SSE, translation, PII redaction
- forms/OTP (grievance)
- moderation (a stub gate is enough; see 4.6)
- voice, images, production concerns

## 3. The mock network (reuse as-is)

Run from the DSS repo root:

```bash
uv run python -m tools.mock_network --port 8078
```

No schema packs needed (`pack_dir` is optional and unused by `/select`). Its answers are fake and only for testing.

| Route | Request essentials | Response |
|---|---|---|
| `POST /discover` | `context.schemaContext`: a list of context URIs whose `#fragment` is the `@type`, e.g. `.../WeatherObservation/v0.1/context.jsonld#openagrinet:WeatherObservation` | `message.catalogs[]` → each with `bppId`, `provider`, `descriptor`, `resources[]` (`id`, `descriptor`, `resourceAttributes`) |
| `POST /select` | `message.contract.commitments[0].resources[0]` = `{id, resourceAttributes: {"@type": ..., ...fields}}` | `message.contract.commitments[0].resources[0].resourceAttributes` = the answer |

How `/select` matches (`tools/mock_network/matching.py`):

| `@type` | Fields read from `resourceAttributes` | Notes |
|---|---|---|
| `openagrinet:WeatherObservation` | `location.geo.coordinates = [lon, lat]` | any point works |
| `openagrinet:MandiPrice` | `supportedCommodities[0].code`, `market.marketCode` | **only pairs the discover response advertised**; built from `benchmarks/questions.toml` |
| `openagrinet:KnowledgeAdvisory` | `topics: [str]` | matched against each question's `match` words in `benchmarks/questions.toml` |

Sample discover payloads: `tools/mock_network/responses/*_discover.json`. To see the exact
request shape the real DSS sends, read `src/dss/adapters/invocation/client.py`
(`build_select_request`) and `src/dss/adapters/discovery/client.py`. That's for reference only; don't import them.

Anything else returns 400 ("the mock has no answer"). For errors, `GET /_bench/misses` lists the missed transaction ids.

## 4. Design

### 4.1 Flow

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant Agent as single agent (pydantic-ai)
    participant Disc as discover tool
    participant Loc as resolve_location tool
    participant Cache as session discovery cache
    participant Gen as tool generator (code)
    participant Net as mock network

    User->>Agent: "Will it rain in Patna tomorrow?"
    Note over Agent: step 1 — tools: discover, resolve_location<br/>capability index + glossary in system prompt
    par capability mapping happens AS the discover call
        Agent->>Disc: discover(capability="weather")
        Disc->>Cache: same session + capability?
        alt miss
            Disc->>Net: POST /discover (schemaContext = weather @type)
            Net-->>Disc: catalogs + resources
            Disc->>Cache: store
        end
        Disc-->>Agent: short summary of candidates
    and only if no coordinates yet
        Agent->>Loc: resolve_location("Patna")
        Loc-->>Agent: lat, lon (hardcoded gazetteer / geocoder)
    end
    Disc->>Gen: discovered resources × SchemaPack
    Gen-->>Agent: typed tools for the NEXT step only<br/>e.g. mausamgram_point_forecast(lat, lon)
    Note over Agent: step 2 — tools: generated provider tools (+ discover for a new capability)
    Agent->>Gen: mausamgram_point_forecast(lat=25.6, lon=85.1)
    Gen->>Net: POST /select (envelope built in code)
    Net-->>Gen: answer resourceAttributes
    Gen-->>Agent: formatted result + source id
    Note over Agent: step 3
    Agent-->>User: answer citing the source
```

Key choices:
- **Capability mapping is not a separate LLM call.** It's the `capability` argument the agent passes
  to `discover` in step 1. That argument is a `Literal[...]` enum built from the registered
  `SchemaPack`s, so the model can only pick a known capability.
- **`discover` and `resolve_location` run in the same step** (parallel tool calls). If the turn
  already has coordinates (the browser case), `resolve_location` is skipped because coordinates are
  shown in the user message, same as bh-oan.
- **Discovered resources become typed tools** for the next step only, via
  pydantic-ai `Tool.from_schema(function, name, description, json_schema)` plus a `DynamicToolset` /
  `@agent.toolset` (present in pydantic-ai 2.74). Check signatures in `.venv` before relying on them.
- **Generated tools can constrain values to what was discovered.** For mandi, the generated tool's JSON
  schema has an `enum` of the commodity codes and market codes that resource advertised, so the model
  can't invent a pair the provider doesn't serve.
- **Follow-ups:** the per-session discovery cache means "and tomorrow?" goes straight to the generated tool
  (2 LLM steps). The tools are rebuilt from the cache on each step.

### 4.2 `SchemaPack`: one class, hardcoded instances

```python
@dataclass(frozen=True)
class SchemaPack:
    capability: str                 # "weather" — the enum value the agent picks
    type: str                       # "openagrinet:WeatherObservation"
    context_uri: str                # ".../WeatherObservation/v0.1/context.jsonld"
    description: str                # glossary text for the system prompt / discover summary
    input_schema: Callable[[dict], dict]
        # discovered resourceAttributes -> JSON schema of the tool args
        # (static for weather; enum of advertised commodities/markets for mandi)
    build_attributes: Callable[[dict, dict], dict]
        # (tool args, discovered resource) -> select resourceAttributes incl. "@type"
    format_result: Callable[[dict], str]
        # select answer resourceAttributes -> compact text for the LLM

    @property
    def schema_context(self) -> str:
        return f"{self.context_uri}#{self.type}"
```

Instances (start with weather, then add the others):

| Capability | Tool args (from `input_schema`) | `build_attributes` output |
|---|---|---|
| `weather` | `lat: float`, `lon: float` | `{"@type": WeatherObservation, "location": {"geo": {"type": "Point", "coordinates": [lon, lat]}}}` |
| `mandi` | `commodity_code: enum[advertised]`, `market_code: enum[advertised]` (descriptions include the human names) | `{"@type": MandiPrice, "supportedCommodities": [{"code": ...}], "market": {"marketCode": ...}}` |
| `advisory` | `topics: list[str]` (short phrases from the question, e.g. crop + problem) | `{"@type": KnowledgeAdvisory, "topics": [...]}` |

Copy the `@type` and context URIs from `tools/mock_network/responses/*_discover.json`.

### 4.3 Tool generation

For each discovered `(catalog, resource)` whose `resourceAttributes["@type"]` matches a registered pack:
- **name:** sanitised from the provider + resource, e.g. `mausamgram_point_forecast`, matching
  `^[a-zA-Z0-9_-]{1,64}$`, unique per step
- **description:** the resource `descriptor.shortDesc`/`longDesc` plus the pack description. (In
  production, treat provider text as untrusted. Fine for the mock.)
- **json_schema:** `pack.input_schema(resource["resourceAttributes"])`
- **function:** a closure that calls `pack.build_attributes(args, resource)`, wraps the result in the select
  envelope (`context` with a new `transactionId`/`messageId`, `bppId`/`bppUri` from the catalog,
  `contract.commitments[0].resources[0]`), POSTs `/select`, and returns
  `pack.format_result(...)` + a `source_id` (provider id + resource id)

Cap at the top-k resources per capability (e.g. 3).

### 4.4 Agent

- one pydantic-ai `Agent`, `parallel_tool_calls=True`
- **system prompt:**
  - persona + rules
  - **capability index and glossary** (each `SchemaPack.description`)
  - "call `discover` before any provider tool"
  - "cite the source id"
  - "if the place is unclear, ask"
- **static tools:** `discover(capability: Literal[...])`, `resolve_location(place: str)`
- **dynamic tools:** generated provider tools (4.3), visible from the step after `discover`
- **deps:**
  - session id
  - coordinates if given
  - the discovery cache (in-memory dict is fine for v0)
  - a list of source ids seen this turn
- **output:** `str` for v0. Optionally `{text, source_ids}` with an output validator that rejects
  source ids not returned by a tool this turn.
- **history:** keep pydantic-ai `ModelMessage`s per session in memory and pass them as `message_history`.

`resolve_location` for v0: a small hardcoded gazetteer (the benchmark districts; see the weather
questions' `lon`/`lat` in `benchmarks/questions.toml`) with a clear "unknown place" result.

### 4.5 Folder layout (suggestion)

```
dss-single-agent/
  README.md            how to run, results
  packs.py             SchemaPack + WEATHER / MANDI / ADVISORY
  network.py           discover/select HTTP client for the mock
  toolgen.py           discovered resources → pydantic-ai tools
  location.py          resolve_location (hardcoded gazetteer)
  agent.py             agent, prompt, static tools, dynamic toolset
  run.py               CLI: ask one question interactively (REPL)
  scenarios.yaml       scripted scenarios (see 4.8)
  run_scenarios.py     fires the scenarios at the agent, prints transcripts, checks expectations
  reports/             JSON + markdown output of each scenario run (git-ignored)
```

### 4.6 Missing, invalid and ambiguous inputs

The LLM reads the schema and the conversation, and asks for what's missing. **Code decides
whether anything is missing**, so the model is never pushed to make up a value.
(With a required parameter, models tend to make up a plausible value rather than ask.)

**Field metadata in `SchemaPack`.** Each input field declares where its value comes from:

| `source` | Meaning | Shown to the LLM as a tool parameter? |
|---|---|---|
| `context` | known from the session (coordinates, language, profile, sender) | No, code fills it in |
| `discovered` | must be a value the provider advertised | Yes, as an `enum` |
| `user` | only the farmer can supply it | Yes, but **optional/nullable** |
| `default` | a sensible default exists | Optional, and code fills it in if absent |

Each field also has a `description`, an optional validator (a regex or range), and an `ask` hint
("Which crop is this for?").

**Check in the generated tool, before any network call:**

```python
missing = [f for f in pack.user_fields if f.required and args.get(f.name) in (None, "")]
invalid = [f for f in pack.user_fields if args.get(f.name) and not f.valid(args[f.name])]
if missing or invalid:
    return {"status": "needs_input",
            "missing": [{"field": f.name, "ask": f.ask} for f in missing],
            "invalid": [{"field": f.name, "reason": ...} for f in invalid]}
# a value matching several options → {"status": "ambiguous", "field": ..., "candidates": [...]}
# otherwise → build_attributes → /select
```

**Prompt rules:**
- Fill every argument you can from the conversation and context.
- Never guess a value the farmer hasn't given.
- On `needs_input`, ask for at most 1–2 fields per question (one at a time on voice).
- On `ambiguous`, ask the farmer to choose among the candidates.
- Never ask again for something already known.

**Remembering answers across turns:**
- **v0:** rely on the history. `needs_input` results and the farmer's answers are in it. Discovery is cached, so the tools are regenerated.
- **v1:** a per-session *pending call* in code, `{capability, resource, collected_args}`. The tool merges in new arguments and only the remaining gaps are asked. This is the same idea as bh-oan's FFS state and DSS ADR-0023 ("settle each ask").

```mermaid
sequenceDiagram
    actor Farmer
    participant Agent
    participant Tool as generated tool (code)
    participant Net as network
    Farmer->>Agent: "Book a soil test"
    Agent->>Tool: soil_test_booking(crop=null, village=null, ...)
    Tool-->>Agent: needs_input: crop, village (+ ask hints)
    Agent-->>Farmer: "Which crop, and which village?"
    Farmer->>Agent: "Wheat, Rampur"
    Agent->>Tool: soil_test_booking(crop="wheat", village="Rampur", ...)
    Tool-->>Agent: ambiguous: village → [Rampur (Patna), Rampur (Gaya)]
    Agent-->>Farmer: "Rampur in Patna or Gaya?"
    Farmer->>Agent: "Gaya"
    Agent->>Tool: soil_test_booking(..., village="Rampur, Gaya")
    Tool->>Net: /select
    Net-->>Tool: result
    Tool-->>Agent: answer + source
    Agent-->>Farmer: answer
```

**Test pack.** The mock network's capabilities need only 1–2 inputs. Add one fake pack with
**4–5 user fields** (e.g. `soil_test_booking`) answered by an in-process stub, not the mock network.
Eval cases for it:
- everything given at once
- nothing given
- one field per turn
- an invalid value
- an ambiguous value
- a farmer who changes an earlier answer
- a value already known from context (must not be asked)

### 4.7 Interactive REPL (`run.py`)

```bash
uv run python run.py                    # REPL, new session
uv run python run.py --lat 25.6 --lon 85.1   # with browser coordinates
uv run python run.py --model openai:gpt-4o-mini
```

Each turn prints the same trace as the scenario runner (below). `/reset` starts a new session,
and `/history` prints the stored messages.

### 4.8 Scenario runner (`run_scenarios.py` + `scenarios.yaml`)

One command fires a set of scripted questions and conversations at the agent and shows what
happened. Nobody should need to write Python to try the agent.

```bash
uv run python run_scenarios.py                 # all scenarios
uv run python run_scenarios.py --only followup # by id or tag
uv run python run_scenarios.py --model openai:gpt-4o-mini --repeat 3
uv run python run_scenarios.py --quiet         # summary table only
```

Prerequisite: the mock network is running (`uv run python -m tools.mock_network --port 8078`).
The runner checks `/discover` is reachable first and fails with a clear message if not.

**Scenario file format.** Turns under `turns` are run one after another in the same session. `history` is
**seeded** as prior conversation (not run), to simulate arriving mid-conversation. `context` holds
what the client would send (browser coordinates, language). `expect` is optional and checked automatically.

```yaml
scenarios:
  - id: weather-single
    tags: [weather, single]
    turns:
      - user: "Will it rain in Patna tomorrow?"
        expect: {capability: weather, tools: [discover, resolve_location, "*forecast*"], answered: true}

  - id: weather-browser-coords
    tags: [weather, location]
    context: {lat: 25.61, lon: 85.14, lang: en}
    turns:
      - user: "Will it rain tomorrow?"
        expect: {not_tools: [resolve_location], answered: true}

  - id: weather-followup
    tags: [weather, followup]
    turns:
      - user: "Weather in Patna this week?"
      - user: "And the day after tomorrow?"
        expect: {not_tools: [discover], max_steps: 2}       # cache hit, no rediscovery
      - user: "What about Gaya?"
        expect: {tools: [resolve_location, "*forecast*"], not_tools: [discover]}

  - id: mandi-with-seeded-history
    tags: [mandi, history]
    history:                                 # seeded, not run
      - user: "I grow potatoes near Mumbai."
      - assistant: "Got it. How can I help with your potato crop?"
    turns:
      - user: "What's today's rate in the mandi?"
        expect: {capability: mandi, args: {commodity_code: "24"}}

  - id: mixed
    tags: [mixed]
    turns:
      - user: "Weather and potato price in Mumbai?"
        expect: {capability: [weather, mandi]}

  - id: capability-switch
    tags: [followup]
    turns:
      - user: "Potato price in Mumbai mandi?"
      - user: "Will it rain there this week?"
        expect: {capability: weather}

  - id: soil-test-slot-filling
    tags: [slots]
    turns:
      - user: "Book a soil test"
        expect: {result_status: needs_input, asks: true}
      - user: "Wheat, Rampur"
        expect: {result_status: ambiguous}
      - user: "The one in Gaya"
      - user: "2 acres, sowing next month"
        expect: {answered: true}

  - id: unsupported
    tags: [negative]
    turns:
      - user: "Book me a train ticket to Delhi"
        expect: {not_tools: ["*forecast*", "*mandi*"], answered: false}
```

**What gets printed for each turn:**

```
━━ weather-followup  [turn 2/3] ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
USER     And the day after tomorrow?
step 1   tools offered: discover, resolve_location, mausamgram_point_forecast
         → mausamgram_point_forecast(lat=25.61, lon=85.14)      312 ms
         ← rain 4 mm, 24–33 °C, humidity 70–88% … [source: mausamgram-mock/res:mausamgram:point-forecast]
step 2   → final answer
ANSWER   Light rain (about 4 mm) is expected in Patna the day after tomorrow …
         (Source: IMD Mausamgram)
stats    steps=2  llm_calls=2  discover=0 (cache hit)  latency=2.4s  tokens=1.9k in / 0.2k out
checks   ✓ not_tools[discover]  ✓ max_steps≤2
```

**At the end**, a summary table (scenario × pass/fail, steps, latency, tokens, discover calls) is
printed and written to `reports/<timestamp>.json` and `reports/<timestamp>.md`, so you can compare runs
across models or variants.

**Supported checks (`expect`):**
- `capability`: a string or list
- `tools` / `not_tools`: glob patterns over tool names called in the turn
- `args`: a subset match on a generated tool's arguments
- `max_steps`
- `answered`: whether the final text answers or asks back / refuses
- `result_status`: `needs_input` / `ambiguous` / `ok`, from the last provider tool
- `asks`: whether the reply is a question

Keep checks loose. They catch regressions, not wording.

**How it works:**
- It uses `agent.iter()` (or `agent.run` + `result.all_messages()`) to record each step: the tools
  offered, tool calls + arguments, tool results (truncated), and the final text.
- It times each step and reads usage from `result.usage()`.
- Seeded `history` is converted to pydantic-ai `ModelRequest`/`ModelResponse` user/assistant text parts.

### 4.9 Later (not v0)

- moderation as a code gate: run in parallel with step 1, and provider tools refuse until it says PROCEED
- forms/OTP with a state machine in code (DSS ADR-0022 pattern)
- a `/v1/turns` adapter so the DSS shadow/compare harness can call it
- variant A (generic `describe_capability` + `select(payload)`) for comparison with generated tools

## 5. Evaluation

### 5.1 Cases (write these before the agent)

These go into `scenarios.yaml` (4.8). The scenario file **is** the eval set, and `run_scenarios.py` is the eval runner.

- **Single-turn:** the 30 questions in `benchmarks/questions.toml`, which the mock can answer.
- **Multi-turn** (about 15–20 to start):
  - follow-up, same capability: "weather in Patna?" → "and the day after?" (expect **no** second discover)
  - place change: "weather in Patna?" → "what about Gaya?"
  - capability switch: "potato price in Mumbai mandi" → "will it rain there this week?"
  - mixed: "weather and potato price in Mumbai" (both capabilities in step 1)
  - correction: "onion price in <market A>" → "no, <market B>"
  - an unknown place → the agent asks
  - an unsupported capability → the agent says so (no made-up answer)
  - browser coordinates given → no `resolve_location` call

Each case records the expected capability, place, provider tool and outcome.

### 5.2 Metrics

| Metric | How |
|---|---|
| Right capability / right tool / right args | automatic, against the case expectations |
| LLM calls (steps) per turn | traces |
| `discover` calls per conversation | traces (should drop on follow-ups) |
| Invalid tool calls / retries | traces |
| Latency per turn (time to first token, total) | timing |
| Tokens per turn | `result.usage()` |
| Answer quality vs the DSS pipeline on the same questions | the DSS pipeline running against the same mock, then compared side by side or with an LLM judge |

## 6. Plan

| Step | Output |
|---|---|
| 1 | Run the mock network, check `/discover` and `/select` by hand with curl for weather, mandi and advisory |
| 2 | `packs.py` + `network.py` (weather only), script calling discover → select without an LLM |
| 3 | `toolgen.py` + `agent.py` for weather end to end (3 steps), plus `run.py` REPL and `run_scenarios.py` with the weather scenarios (4.7, 4.8) |
| 4 | Discovery cache, multi-turn conversations, `resolve_location` |
| 5 | Add the mandi (enum-constrained tools) and advisory packs |
| 5b | Field `source` metadata + `needs_input` / `ambiguous` checks (4.6), plus the fake 4–5-field test pack with a stub |
| 6 | Eval cases + runner, metrics report, comparison with the DSS pipeline on the same questions |

Report after step 3 (does generation via `Tool.from_schema` work cleanly?) and after step 6.

## 7. Success signals

- weather/mandi/advisory single-turn: correct tool and args on ≥ 90% of benchmark questions
- follow-ups use **no** repeat discovery and take 2 LLM steps
- mixed questions get both capabilities discovered in one step
- invalid tool-call rate ≤ 5% of turns
- latency clearly below the DSS pipeline on the same mock and model

## 8. Prompt for the experiment session

See `HANDOFF_PROMPT.md` in the project root.
