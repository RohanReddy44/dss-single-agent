# Single-agent DSS: architecture

**Status:** working experiment (updated 2026-11-26). It runs against DSS's mock network and the real OAN network.
**Related:** [experiment-brief.md](experiment-brief.md) (the original brief) ·
[comparison-dss-vs-single-agent.md](comparison-dss-vs-single-agent.md) (measured results) ·
[confirmation-and-deferred-tools.md](confirmation-and-deferred-tools.md) (multi-field forms and booking confirmation)

The single agent answers a farmer's question with **one LLM agent loop and a handful of tools**, instead of
DSS's fixed intent → discovery → planner → composer pipeline. It talks to the Beckn network directly
(`/discover`, `/select`). Its provider tools are **generated at runtime** from what the network advertises and
the capability's **schema pack**. There is **no capability-specific code**.

---

## 1. Big picture

```mermaid
flowchart LR
    subgraph clients["Entry points"]
        UI["Streamlit UI<br/>agent-ui"]
        REPL["REPL<br/>agent-repl"]
        SC["Scenario runner<br/>agent-scenarios"]
        CMP["DSS comparison<br/>agent-compare"]
    end

    subgraph core["src/dss_single_agent"]
        RT["run_turn()<br/>agent.py"]
        AG["pydantic-ai Agent<br/>gemma-4-31b-it"]
        TL["tools.py<br/>discover · resolve_location<br/>generated provider tools"]
        RG["registry.py +<br/>schema_pack.py"]
        NW["network.py<br/>Beckn envelopes"]
        OB["observability.py"]
    end

    subgraph data["Data, outside src/"]
        CFG["config/capabilities.yaml<br/>config/gazetteer.yaml"]
        SP["schema-packs/<br/>profile.json · attributes.yaml · examples"]
        SK["skills/*.md<br/>optional provider hints"]
        PR["prompts/system.j2"]
    end

    clients --> RT --> AG
    AG <--> TL
    TL --> RG
    TL --> NW
    RG --> CFG & SP & SK
    AG --> PR
    NW <--> BN[("Beckn network<br/>mock :8078 or real :9000")]
    AG --> LLM[("LiteLLM<br/>OpenAI-compatible")]
    RT --> OB --> LF[("Langfuse")]
```

| Piece | What it does |
|---|---|
| `agent.py` | builds the agent (model, prompt, tools); `run_turn()` runs one turn, **streamed**, and records a trace |
| `tools.py` | **every tool in one file**: `discover`, `resolve_location`, the generated provider tools, and registration |
| `schema_pack.py` | deterministic reader for a schema pack: settable fields, types, allowed values, examples, "needs location" |
| `registry.py` | capabilities = `config/capabilities.yaml` + the schema pack + an optional `skills/<name>.md` hint |
| `network.py` | builds the `/discover` and `/select` envelopes (as DSS does) and calls the network |
| `state.py` | `Session` (history, discovery cache, client context); `Trace` (what happened in a turn) |
| `observability.py` | Langfuse via OpenTelemetry: one `dss-single-agent` trace per turn, grouped by session |
| `prompts/system.j2` | the system prompt: how to work, how to build `attributes`, rules |

---

## 2. One turn

### A new question

```mermaid
sequenceDiagram
    autonumber
    actor F as Farmer
    participant A as Agent (LLM)
    participant D as discover
    participant L as resolve_location
    participant G as generated tool
    participant N as Beckn network

    F->>A: Will it rain in Pune tomorrow?
    Note over A: step 1, tools: discover, resolve_location
    par in parallel
        A->>D: discover(capability="weather")
        D->>N: POST /discover (schemaContext = pack @type)
        N-->>D: catalogs + resources (advertisements)
        D-->>A: tools now available: mausamgram_weather
    and
        A->>L: resolve_location("Pune")
        L-->>A: lat 18.52, lon 73.856
    end
    Note over A: step 2, the generated tool appears
    A->>G: mausamgram_weather(resource_id, attributes={location.geo})
    G->>G: shape fixes → fill from resource → checks → structural fields
    G->>N: POST /select
    N-->>G: answer (one resource per day)
    G-->>A: status ok + answer + source_id
    Note over A: step 3, answer streamed
    A-->>F: No rain is expected in Pune tomorrow… (Source: mausamgram/…)
```

### A follow-up

The session keeps the **message history** and a **discovery cache**, so a follow-up skips steps:

```mermaid
sequenceDiagram
    actor F as Farmer
    participant A as Agent (LLM)
    participant G as generated tool (from cache)
    participant N as Beckn network

    F->>A: And the day after?
    Note over A: the history already holds the daily forecast
    A-->>F: answer in 1 step (first token ≈ 0.2 s)

    F->>A: What about Nashik?
    Note over A: the tool is already offered (cache); no discover
    A->>G: resolve_location → mausamgram_weather(Nashik)
    G->>N: POST /select
    N-->>G: answer
    A-->>F: answer
```

| Turn type | LLM steps | Typical first token (real network) |
|---|---|---|
| New question | 3 (discover + resolve → tool → answer) | 2–3 s |
| Two capabilities in one question | 3–4 (both discovered in step 1) | ~4–5 s |
| Follow-up answerable from history | 1 | ~0.2 s |
| Follow-up needing new data | 2–3 (no rediscovery) | ~2–3 s |
| Missing input (e.g. no crop) | 1–2, then a question back | < 1 s |

---

## 3. How provider tools are generated

Nothing in the code knows what "weather" or "mandi" is. Each generated tool comes from two sources:

- **The advertisement** (`/discover`): who provides what, and which values each resource offers, such as the
  commodities a market trades.
- **The schema pack** (`schema-packs/<Type>/v0.1/`): which fields a request may set, their types and nesting, the allowed
  values, examples, and whether the capability needs a location.

```mermaid
flowchart TB
    subgraph inputs["Inputs"]
        DR["/discover response<br/>catalogs → resources → resourceAttributes"]
        PK["Schema pack<br/>profile.json · attributes.yaml · examples/"]
        SK["skills/&lt;cap&gt;.md<br/>(optional)"]
    end

    DR --> OF["Offer per provider<br/>sorted, top-3 providers"]
    PK --> PS["Pack: settable fields,<br/>types, allowed values, examples,<br/>@type, @context, subject category,<br/>needs_location"]

    OF --> T["Tool per (provider, capability)<br/>name: agmarknet_mandi"]
    PS --> T
    SK --> T

    T --> SCH["JSON schema<br/>resource_id: enum of advertised ids<br/>attributes: object"]
    T --> DESC["Description<br/>• fields as JSON shapes from the pack<br/>• what is common to all resources<br/>• per-resource advertised values<br/>• optional skill hint"]
```

Example: the mandi tool's description, all generated:

```text
Agmarknet Vistaar — Minimum, maximum and modal prices per commodity per market…
Fields a request may set in `attributes` (schema pack MandiPrice/v0.1), as the JSON shape to send:
- "supportedCommodities": [{"code": "…"}]   (code e.g. "COTTON", "ONION")
- "market": {"marketCode": "…", "marketName": "…", "district": "…", "state": "…", "location": {"geo": "…"}}
- "validity": {"startsAt": "<date-time>", "endsAt": "<date-time>"}
- …
Advertised resources (pick one as resource_id; copy any codes exactly):
(Choosing a resource_id sets its advertised market for you.)
- resource:mandi-price:market:164: …  {"supportedCommodities":[{"code":"23","name":"Onion"},…],"market":{…"Pune APMC"…}}
<skills/mandi.md: always send a validity window; 7 days back from today…>
```

### What happens when a generated tool is called

Before any network call, code checks and completes the request:

```mermaid
flowchart LR
    IN["model's call<br/>resource_id + attributes"] --> C1["1. Coerce shapes<br/>['23'] → [{code:'23'}]"]
    C1 --> C2["2. Fill from resource<br/>copy the identifying object<br/>(e.g. market) of the chosen resource"]
    C2 --> C3{"3. Check against pack<br/>and advertisement"}
    C3 -- "field not settable" --> INV["invalid<br/>+ did_you_mean shape"]
    C3 -- "value not in advertised list" --> NI["needs_input<br/>+ what is advertised"]
    C3 -- ok --> C4["4. Structural fields from pack<br/>@context · @type ·<br/>informationMode · subjectCategories"]
    C4 --> SEL["POST /select<br/>(DSS-style envelope)"]
    SEL -- 200 --> OK["ok: answer + source_id"]
    SEL -- 4xx/5xx --> ERR["error + provider message<br/>(model fixes and retries)"]
    INV & NI & ERR --> BACK["back to the model"]
```

| Rule | Where it comes from | Example |
|---|---|---|
| Only settable fields | pack `profile.json` `filterable_paths` (as in DSS) | `{"commodity": "24"}` → `invalid`, did you mean `supportedCommodities[].code` |
| Use an advertised value from a list | the advertisement (lists only, as in DSS) | potato at Bangalore → `needs_input`, advertised: Apple, Cotton |
| `resource_id` implies its identity | fields that differ between a provider's resources | choosing market `164` fills `market` (code, district `"364"`, state `"MH"`, location) |
| Structural fields | pack `x-jsonld` + `subjectCategories` const | `@context`, `@type`, `informationMode: OnDemand`, `subjectCategories: ["Market"]` |
| Needs a location | pack `indexable_paths` contains `location` | weather, mandi: yes; advisory: no |

---

## 4. Where the knowledge lives

| Kind of knowledge | Where | Changes when |
|---|---|---|
| Which capabilities exist | `config/capabilities.yaml` (name, pack, one-line summary) | a capability is added |
| Request shape, types, allowed values | **schema pack** (vendored copy of `network-specs`) | the schema changes; update the pack copy |
| What a provider offers | **advertisement**, read live from `/discover` | the provider changes its catalog |
| Provider quirks the pack can't express | `skills/<cap>.md`, optional (only `mandi.md` today: the validity window, from DSS PR #188) | the provider's rules change |
| How to behave | `prompts/system.j2`: generic, names no capability | rarely |
| Place names → coordinates | `config/gazetteer.yaml` (v0 stand-in for a geocoder) | – |

Python changes only for new *generic* behaviour, never for a new capability.

---

## 5. Single agent vs DSS pipeline

```mermaid
flowchart TB
    subgraph DSS["DSS pipeline: about 5–6 LLM calls per turn, mostly in series"]
        direction LR
        Q1["question"] --> I["intent<br/>(LLM)"]
        Q1 --> M["moderation<br/>(LLM, parallel)"]
        I --> DI["discovery<br/>(code)"]
        DI --> P1["planner<br/>(LLM ×2–3)"]
        P1 --> S1["/select"]
        S1 --> C["composer<br/>(LLM, streams)"]
        C --> A1["answer"]
    end

    subgraph SA["Single agent: about 3 LLM calls per turn"]
        direction LR
        Q2["question"] --> L1["LLM step 1<br/>discover ∥ resolve_location"]
        L1 --> L2["LLM step 2<br/>generated tool → /select"]
        L2 --> L3["LLM step 3<br/>answer (streams)"]
        L3 --> A2["answer"]
    end
```

| | DSS pipeline | Single agent |
|---|---|---|
| Shape | fixed stages: intent → discovery → planner → composer | one agent loop with tools |
| LLM calls per turn (measured) | 5.5 | 3.1 |
| Who decides the capability | an intent LLM call | the `capability` argument of `discover` (an enum) |
| Discovery | every turn | once per session per capability (cached) |
| Follow-ups | the whole pipeline reruns; the client resends the transcript | history plus cache; often 1–2 steps |
| Request shape | `describe_capability` tool + planner skill + validation | the same pack data in the tool description + the same checks in code |
| Provider quirks | Market skill (loaded on demand) + MandiPrice-only code fallback | optional `skills/mandi.md`; no capability code |
| Answer writing | separate composer LLM | the same agent, streamed |
| First token, real network (median) | 5.4–5.6 s | **2.5–2.8 s** |
| Answered (24 measured turns) | 16 full, 1 partial | **20** |

Ideas taken from DSS as they are: the envelope format (`senderId`, `receiverId`, `networkId`, commitment
`status`), the "settable fields" and "advertised lists only" rules, structural fields from the pack, the generic
free-text rule ("name the subject, never copy provider categories"), and the mandi validity window.

What the single loop removes: a second model re-reading intent's output, repeated discovery, the serial
intent → planner hand-off, and a separate composer call.

---

## 6. State, streaming and observability

```mermaid
flowchart LR
    subgraph S["Session (per conversation)"]
        H["history<br/>pydantic-ai messages"]
        DC["discovery cache<br/>capability → offers"]
        CX["client context<br/>lat/lon → nearest place"]
    end
    subgraph T["Trace (per turn)"]
        OFF["tools offered per step"]
        CALLS["tool calls: args, sent,<br/>result, ms"]
        TT["step_ms, ttft_ms, tokens"]
    end
    S --> RT["run_turn"] --> T
    RT -- "on_text(chunk)" --> UI["UI (streams the answer)"]
    RT --> LF["Langfuse: trace dss-single-agent<br/>session = Session.id<br/>score ttft_ms"]
```

- **Streaming:** every model call is streamed (`node.stream`), and text goes to an `on_text` callback. The UI renders it live.
- **TTFT:** per turn, from the message arriving to the first answer token. It's in the trace, in the UI caption, and in
  Langfuse as a `ttft_ms` score. Per LLM call, Langfuse shows TTFT on each generation automatically (pydantic-ai's
  `time_to_first_chunk`).
- **Langfuse:** one trace per turn named `dss-single-agent`, environment `single-agent`, grouped by session and
  tagged with scenario ids. The children are the model generations and every tool call, generated tools included.

---

## 7. Running it

```bash
uv run agent-ui                 # Streamlit chat with per-turn trace (http://localhost:8501)
uv run agent-repl               # terminal REPL
uv run agent-scenarios --only weather,mandi --quiet   # eval scenarios against the mock
uv run agent-smoke mandi        # print a generated tool from a live discover (no LLM)
uv run agent-compare            # DSS vs single agent, time to first token

# real network instead of the mock
NETWORK_BASE_URL=http://127.0.0.1:9000/consumer NETWORK_SENDER_ID=… NETWORK_HOST_ID=… uv run agent-ui
```

Configuration is in `.env` (see `.env.example`): the LLM gateway and model (`openai-chat:` prefix; plain `openai:`
is the Responses API, which breaks when tools appear mid-run), the network base URL and ids, and the Langfuse keys.

---

## 8. Evaluation so far

| Where | Result |
|---|---|
| Mock, 46 scenarios (30 DSS benchmark questions + multi-turn) | every benchmark question gets a correct `/select`; 36/46 pass the strict checks. Most failures were an unneeded parallel `resolve_location` on advisory questions |
| Mock, 10-scenario regression subset (latest) | 9/10 |
| Real network | weather (per-day), mandi (Pune), advisory all answered end to end |
| vs DSS, real network, same model | first token about 2× faster; answered 20 against 16 of 24 turns; see the comparison doc |

---

## 9. Known gaps and next steps

| Gap | Notes / next step |
|---|---|
| Date window off by one ("compare prices" asked for 19–25 Nov instead of 18–25) | make the mandi skill stricter, or compute the window in code from a duration |
| An unneeded `resolve_location` in parallel on advisory questions | harmless (no extra step); the prompt marks location-based capabilities, and the model sometimes resolves anyway |
| The mock is narrower than the schema (advisory expects the crop inside `topics`) | handled by the generic free-text rule; the real network accepts schema-correct requests |
| Provider rules missing from the pack (validity window, one commodity per request) | an optional skill, or a provider error the agent reads and recovers from; better fixed upstream in the pack (DSS TODO #55) |
| Gazetteer instead of a geocoder | fine for the experiment; "nearby" uses the nearest gazetteer place to the device coordinates |
| Scenario runner marks answers from history as "not answered" | the classification needs to count a grounded answer from history |
| Forms and confirmation | done for one hand-written stub (fertiliser booking): slot filling, and an exact-YES confirmation enforced in code; see [confirmation-and-deferred-tools.md](confirmation-and-deferred-tools.md). OTP workflows (grievance) are next |
| Not in v0 | moderation gate, translation, PII redaction, the `/v1/turns` HTTP contract |

---

## 10. How we got here

The decisions behind today's design, in order, so they aren't relitigated.

1. **Typed tools, then generic tools.** Weather started as a typed tool (lat/lon). Per-capability code was ruled
   out, so every provider tool became generic: `resource_id` (enum of advertised ids) + `attributes` (object).
2. **Skills, then schema packs.** Per-capability skill files scored 45/45 on the mock, but skills go stale when a
   schema changes. Advertisements alone scored 4/45 (the agent guessed shapes such as `{"commodity": "24"}`).
   The request shape now comes from the **schema pack** (`profile.json`, `attributes.yaml`, examples): 36/46.
3. **Skills became optional**, for provider quirks a pack can't express. Only `skills/mandi.md` exists (the
   validity window rules from DSS PR #188), preferred over a time rule in the generic prompt.
4. **Generic rules ported from DSS's planner skill** (`prompts/planner/en/skills/provider-invocation.md`): pick codes
   from advertised lists; write free text yourself (name the subject, never copy provider categories); read the
   whole conversation.
5. **Checks in code before `/select`:** fields must be settable in the pack (else `invalid` + `did_you_mean`);
   values must be in the resource's **advertised lists** (lists only, as in DSS: constraining advertised scalars
   wrongly blocked `validity`).
6. **Fills in code:** `["23"]` → `[{"code": "23"}]`; the whole advertised object that identifies the chosen
   resource (e.g. `market`); structural fields from the pack (`@context`, `@type`, `informationMode`, `subjectCategories`).
7. **Tool descriptions show nested JSON templates**, not flat dotted paths. This removed the
   `supportedCommodities` nesting slips; the first try is now correct.
8. **Device coordinates → nearest gazetteer place** in the prompt ("near Mumbai"), which fixed "mandi price nearby".
9. **English only** for now.
10. **Forms and confirmation** (2026-11-26): a hand-written provider-API tool (fertiliser booking) shaped like a
    future generated one; the LLM decides how many fields to ask per turn; bookings pause with pydantic-ai deferred
    tools and only an exact YES as the next message commits them.

---

## 11. Gotchas

Things that cost time once. Setup problems (ports, `uv run --no-sync`, model choice) are in the README's
troubleshooting table.

| Gotcha | Fix |
|---|---|
| pydantic-ai 2.x `openai:` is the **Responses API**; it sends an `additional_tools` item when tools appear mid-run, and vLLM behind LiteLLM returns 400 | use `openai-chat:` (Chat Completions), as DSS does |
| `run.usage` is a property, not a method | – |
| `Tool.from_schema` skips argument validation | the `resource_id` enum isn't enforced by pydantic-ai, so code checks it |
| `load_dotenv()` without a path fails when Python reads from stdin (`find_dotenv`) | pass the path: `load_dotenv(ENV_FILE)` |
| Streamlit "magic" renders bare expressions (a stray `None` appeared) | `.streamlit/config.toml` `magicEnabled=false`; `agent-ui` also passes the flag |
| Streaming moved model time inside the request node, breaking per-step timing | time each `node.stream()` |
| Langfuse v4 is events-only: `GET /api/public/traces` and scores GET return 404 | read `/api/public/v2/observations`; scores are POST only |
| Langfuse maps pydantic-ai's `time_to_first_chunk` to per-generation TTFT | no span patching needed |
| The **real network** needs a DSS-style envelope: `senderId`, `receiverId` (the host for discover, `bppId` for select), `networkId`, `bppUri`; commitment `status: {descriptor: {code: DRAFT}}`; offer id `offer:open-data`; `resourceAttributes.@context` | built in `network.py` and `tools._with_structure` |
| Real Agmarknet needs a **validity window**, **exactly one commodity** per request, and the whole `market` object (numeric district, state code) | the mandi skill + the resource-object fill; the agent splits requests after reading the provider error |
| Real weather answers with **one resource per day** | `network.select` returns a list |
| Real Agmarknet: a today-only window gives an upstream 400 (data lags by days); some markets always 502; occasional 403 | provider-side |
| DSS's `.env.local` is `export …` lines and must be sourced; a commented-out `DSS_GATEWAY_URL` makes plain model names fail ("Unknown model… cerebras:") | set `DSS_GATEWAY_URL` to the gateway and use plain model names |
| pydantic-ai deferred tools: a paused call stays in the history as a tool call with no result | the next run must settle it with `deferred_tool_results` (approve or `ToolDenied`); a denial can carry the farmer's new message in the same request |
