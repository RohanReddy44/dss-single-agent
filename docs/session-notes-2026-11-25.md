# Session notes, 2026-11-25: what was built, learned and decided

A compact record of the first implementation session, so nothing is lost. Details live in:
[architecture.md](architecture.md) · [comparison-dss-vs-single-agent.md](comparison-dss-vs-single-agent.md) ·
[design-generic-packs-and-workflows.md](design-generic-packs-and-workflows.md) · [experiment-brief.md](experiment-brief.md)

Nothing is committed. All work is in the working tree.

---

## 1. State of the code

| Path | What |
|---|---|
| `src/dss_single_agent/agent.py` | agent build, Jinja prompt render, `run_turn()`: **streamed**, records the trace, TTFT, Langfuse span |
| `src/dss_single_agent/tools.py` | **all tools**: `discover`, `resolve_location`, generated provider tools (one per provider × capability), `register()` |
| `src/dss_single_agent/schema_pack.py` | deterministic pack reader: settable fields (`filterable_paths` minus answer-only arrays), types, enums, examples, `needs_location`, `subject_category`, `@type`/`@context`; `get_path()` |
| `src/dss_single_agent/registry.py` | capabilities = `config/capabilities.yaml` + pack + optional `skills/<name>.md` hint; `use_skills(on)` |
| `src/dss_single_agent/network.py` | DSS-compatible Beckn envelopes (see §3); `discover`/`select`; returns a list when the answer has several resources |
| `src/dss_single_agent/state.py` | `Session` (history, discovery cache, context), `Offer`, `Trace`, `ToolCall`, `Deps` |
| `src/dss_single_agent/location.py` | gazetteer lookup (`config/gazetteer.yaml`) + `nearest(lat, lon)` for device coordinates |
| `src/dss_single_agent/observability.py` | Langfuse via OTel; root span `dss-single-agent`, session grouping, `ttft_ms` score |
| `apps/show.py` (was `src/dss_single_agent/show.py`) | trace printer + `expect` checks (`capability`, `tools`, `not_tools`, `attrs`, `max_steps`, `answered`, `asks`, `says`, `not_says`, `cites_source`) |
| `apps/{ui,repl,scenarios,smoke,compare}.py` (moved out of `src/` on 2026-11-26) | entry points (below) |
| `config/` · `schema-packs/` · `skills/` · `prompts/system.j2` · `scenarios.yaml` | data outside `src/`; packs copied from DSS `var/schema-packs` |

**Commands:**
```bash
uv run agent-ui | agent-repl | agent-scenarios [--only ids,tags] [--quiet] [--no-skills] | agent-smoke <cap> ['<attrs json>'] [resource_id] | agent-compare [--only q-,c-,f-]
# real network instead of the mock (shell env beats .env)
NETWORK_BASE_URL=http://127.0.0.1:9000/consumer NETWORK_SENDER_ID=network-host.example NETWORK_HOST_ID=network-host.example uv run agent-ui
# DSS mock network (must use --no-sync: plain uv run hangs syncing the spacy model)
cd ../decision-support-system && uv run --no-sync python -m tools.mock_network --port 8078
```

**Environment (`.env`, git-ignored):**
- LLM: `OPENAI_BASE_URL`, `OPENAI_API_KEY` (the dev LiteLLM), `SINGLE_AGENT_MODEL=openai-chat:gemma-4-31b-it`.
- Langfuse: DSS project keys, `LANGFUSE_BASE_URL=http://localhost:3000`, `LANGFUSE_TRACING_ENVIRONMENT=single-agent`.
- Network: `NETWORK_*`, optional.

---

## 2. How it evolved (key decisions)

1. **Typed tools, then generic tools.** Weather started as a typed `SchemaPack` (lat/lon). The user ruled out
   per-capability code, so everything became generic: tool = `resource_id` (enum) + `attributes` (object).
2. **Skills, then schema packs.** Per-capability skill files gave 45/45 on the mock. The user objected because
   skills go stale when a schema changes, so request shape now comes from the **schema pack**
   (`profile.json`/`attributes.yaml`/`examples`). Advertisement alone gave 4/45 (the agent guessed `{"commodity": "24"}`);
   pack + advertisement gives 36/46.
3. **Skills are now optional, for provider quirks the pack can't express.** Only `skills/mandi.md` exists: the
   validity window rules from DSS PR #188. The user preferred this to a time rule in the generic prompt.
4. **Generic rules ported from DSS's planner skill** (`prompts/planner/en/skills/provider-invocation.md`):
   pick codes from advertised lists; write free text yourself (name the subject, never copy provider categories);
   read the whole conversation.
5. **Checks in code before `/select`:**
   - fields must be settable (pack) → `invalid` + `did_you_mean` shape;
   - values must be in the **advertised lists** (lists only, as in DSS; constraining advertised scalars wrongly
     blocked `validity`) → `needs_input` + what's advertised.
6. **Fills in code:**
   - shape coercion: `["23"]` → `[{"code": "23"}]`;
   - fields identifying the chosen resource: the whole advertised object (e.g. `market`) is copied;
   - structural fields from the pack: `@context`, `@type`, `informationMode: OnDemand`, `subjectCategories`.
7. **Tool description shows nested JSON templates**, not flat paths. This removed the
   `supportedCommodities` nesting slips; the first try is now correct.
8. **English only** for now. Hindi scenario removed.
9. **Device coordinates → nearest gazetteer place** in the prompt ("near Mumbai") fixes "mandi price nearby".

---

## 3. Gotchas worth remembering

| Gotcha | Fix |
|---|---|
| pydantic-ai 2.x: `openai:` = **Responses API**; it sends an `additional_tools` item when tools appear mid-run; vLLM behind LiteLLM returns 400 | use `openai-chat:` (Chat Completions), as DSS does |
| `run.usage` is a property, not a method | – |
| `Tool.from_schema` skips arg validation | the enum on `resource_id` isn't enforced, so code checks it |
| Python 3.14t; `load_dotenv()` from stdin fails (`find_dotenv`) | pass the path: `load_dotenv(ENV_FILE)` |
| Streamlit "magic" writes bare expressions (`None` appeared) | `.streamlit/config.toml` `magicEnabled=false`; `agent-ui` passes the flag |
| Streaming moved model time inside the request node, breaking per-step timing | time each `node.stream()` |
| Langfuse v4 events-only: `/api/public/traces` and scores GET return 404 | use `/api/public/v2/observations`; scores are POST only |
| Langfuse maps pydantic-ai `time_to_first_chunk` to per-generation TTFT automatically | no span-patching hook needed |
| **Real network** needs DSS-style context: `senderId`, `receiverId` (= host for discover, `bppId` for select), `networkId`, `bppUri`; commitment `status: {descriptor: {code: DRAFT}}`; offer id `offer:open-data`; `resourceAttributes.@context` | done in `network.py` / `tools._with_structure` |
| Real Agmarknet needs a **validity window**, **exactly one commodity** per request, and the whole `market` object (numeric district, state code) | skill + resource-object fill; the agent splits requests after reading the provider error |
| Real weather answers with **one resource per day** | `network.select` returns a list |
| Real Agmarknet: a today-only window gives an upstream 400 (latest data was 18 Nov); Rahuri always 502; occasional 403 | provider-side |
| `qwen3.5-27b` on the dev gateway rejects tool calls | use `gemma-4-31b-it` |
| DSS `.env.local` is `export …` lines: it must be sourced; a commented-out `DSS_GATEWAY_URL` makes plain model names fail ("Unknown model… cerebras:") | set `DSS_GATEWAY_URL` to the dev LiteLLM + plain model names |

---

## 4. Results

**Mock scenarios** (`scenarios.yaml`, 46): every one of the 30 DSS benchmark questions sends the correct `/select`.
- Pack-only, full run: 36/46. Remaining failures: an unneeded parallel `resolve_location` on advisory questions;
  `says` wording.
- Latest 10-scenario subset: 9/10.

**Real network:** weather (per-day), mandi (Pune APMC), advisory (Bharat-Vistaar corpus) all answered end to end.

**DSS vs single agent** (real network, same `gemma-4-31b-it` via the dev LiteLLM). Full tables in the comparison doc.

| | DSS | Single agent |
|---|---|---|
| TTFT median, single questions | 5.4 s | **2.5 s** |
| TTFT median, complex | 8.6 s | **4.8 s** |
| TTFT median, follow-ups | 4.7 s | **2.4 s** (0.2 s when answered from history) |
| Faster first token | – | 33 / 34 turns (+1 tie) |
| LLM calls per turn | 5.5 | 3.1 |
| Per-call TTFT | 0.51 s | 0.28 s |
| Answered (24 turns) | 16 + 1 partial | **20** |

- The **extra gateway hop was not the cause**: removing it barely changed DSS. The gap is the number of serial
  calls (intent → planner ×2–3 → composer) plus slower per-call first tokens (probably larger prompts).
- **DSS failed every Pune mandi question.** It also answered a whitefly question for cotton when the farmer hadn't
  said cotton, while the single agent asked for the crop.

---

## 5. Design discussion outcomes (not built)

Captured in `design-generic-packs-and-workflows.md`:
- **Coming changes:** packs become generic (no request fields). Each provider publishes its API via
  **`schema_api_url`** (OpenAPI) in discover. Actions beyond `/select` (`/init`, `/support`, `/status`) carry
  multi-turn **workflows** (PM-KISAN: ID → init/OTP → support → status).
- **Agreed:** no `x-oan-source` style annotations. The agent infers value sources (workflow memory, context,
  constants, farmer), with a **grounding check** in code against invented IDs. Only network-wide conventions are
  needed: payload location per action, and a privacy marker (`writeOnly`).
- **Capability mapping by content, not name:**
  - a live index built from advertisements (pack `discovery_fields`) in the prompt;
  - `find()` for large vocabularies;
  - an optional **deployment glossary** (aliases, local terms). DSS's `schemes.csv` was rejected as India/scheme-specific;
  - later, the **network capability registry API** (capability → schemas).
- **Loadable skills** for procedures ("money not received": check status, then offer to file), generic plus
  programme-specific with `applies_to`. "Where is my money" is really payment status, which the network doesn't offer yet.
- The **existing Grievance pack already has** an `actions` band per desk (action, description, schema,
  `attributesAt`) and `x-oan-fields` (`mustSend` / `maySend` / `comesBack`). The DSS mock serves `/init`,
  `/support`, `/status` (OTP `1234`).
- **MCP:** our runtime tool generation is essentially MCP `tools/list`, and capability mapping is a registry
  search. Option B: one "OAN network MCP server" in front of Beckn, so any agent can use the network; providers
  can move to their own MCP servers later.
- **Beckn:** the team broadly agrees it adds engineering cost while the same team writes all the adapters.
  Leadership backs it as OAN's "N×N interoperability / not owned by a single organization" building block
  (openagrinet.global). The suggested position: keep Beckn as the network standard, but contain it behind one
  tool layer so it stops driving product design, and measure direct-adapter vs Beckn paths before arguing.

---

## 6. Next steps (ordered)

1. Registry interface (capability → several schemas; YAML now, registry API later).
2. Grievance on the mock: per-action tools, workflow memory, grounding check, PII masking, scenarios
   (OTP, no OTP, wrong OTP, missing or invented ID, "money not received").
3. Live index + `find()` + optional glossary; loadable skills (`load_skill`, `applies_to`).
4. Prototype provider-API tools from local OpenAPI files until `schema_api_url` exists.
5. Optional: wrap the tool layer as an MCP server and rerun `agent-compare` to measure the MCP hop.
6. Small fixes: compute the mandi date window in code (off-by-one seen); count history-grounded answers as
   answered in the runners; stream progress in the UI before the first token; `--repeat` for comparisons.
