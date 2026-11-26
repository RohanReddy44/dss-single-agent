# Confirming bookings: deferred tools and the YES rule

How the single agent asks the farmer to confirm before anything that commits them (a booking, later a payment or
a grievance filing), and why the LLM can't confirm on the farmer's behalf.

Built on pydantic-ai **deferred tools** (human-in-the-loop tool approval):
<https://pydantic.dev/docs/ai/tools-toolsets/deferred-tools/#human-in-the-loop-tool-approval>

Today the only tool that uses it is the hand-written fertiliser booking stub (`stub_apis.py`), which stands in for
a tool that will be generated at runtime from a provider's API ([design](design-generic-packs-and-workflows.md) §4–5).

---

## 1. The rule

1. When every field is valid, the tool gets a **quote** and **pauses**. Nothing is booked.
2. The reply is a **confirmation request written by code** from the provider's quote, ending with
   "Reply **YES** to confirm, or tell me what to change."
3. Only the farmer's **very next message** can approve it, and only if the whole message is `yes` or `confirm`
   (case and punctuation ignored). Code checks this before the LLM sees the message.
4. Anything else ("ok", "yes but 8 bags", a question) **denies** the paused call. The message goes to the LLM as a
   normal turn. If the farmer still wants the booking, the LLM calls the tool again and a fresh request goes out.
5. A paused call lasts one message. A YES that comes later doesn't book; it gets a fresh request.

Why code and not the LLM:
- **Consent:** whether the farmer agreed is decided by an exact match, not by the model's reading of "ok".
- **Exactness:** the farmer approves the provider's own quote, rendered by code. The model can't misstate the
  quantity or price in the request the farmer says YES to.
- **Binding:** an approval applies to one paused tool call with its arguments. pydantic-ai re-runs that same call,
  so a YES can't be applied to different values.

---

## 2. Flow

```mermaid
sequenceDiagram
    actor Farmer
    participant Turn as run_turn (agent.py)
    participant LLM
    participant Tool as booking tool (stub_apis.py)
    participant Prov as provider (stub)

    Farmer->>Turn: "Book 4 bags of DAP for maize to Akola tomorrow"
    Turn->>LLM: message
    LLM->>Tool: book_fertiliser(crop, fertiliser, quantityBags, ...)
    Tool->>Tool: checks (required, enums, ranges, grounding)
    Tool->>Prov: quote (commit=False)
    Prov-->>Tool: summary + price
    Tool--xTurn: raise ApprovalRequired(metadata=summary)
    Note over Turn: run ends with DeferredToolRequests<br/>session.pending_approval = [call id]
    Turn-->>Farmer: code-written summary + "Reply YES to confirm"

    alt next message is exactly YES / confirm
        Farmer->>Turn: "YES"
        Turn->>Turn: settle_pending → approvals {id: True}
        Turn->>Tool: same call re-run, ctx.tool_call_approved = True
        Tool->>Prov: book (commit=True)
        Prov-->>Tool: booking id
        Tool-->>LLM: ok + booking
        LLM-->>Farmer: "Booked, FB-69E440 …"
    else anything else
        Farmer->>Turn: "Make it 8 bags"
        Turn->>Turn: settle_pending → approvals {id: ToolDenied("Not done …")}
        Turn->>LLM: denial + farmer's message (one request)
        LLM->>Tool: book_fertiliser(..., quantityBags=8)
        Tool--xTurn: ApprovalRequired (new quote)
        Turn-->>Farmer: new summary + "Reply YES to confirm"
    end
```

---

## 3. Where the code is

Read in this order: it follows one booking from quote to commit.

| Step | Where | What |
|---|---|---|
| Mark the operation | `src/dss_single_agent/stub_apis.py`, `FERTILISER_BOOKING` (`needs_confirmation=True`) | this operation commits the farmer |
| Pause | `stub_apis.py`, `make_tool` → `call` | checks pass and `not ctx.tool_call_approved` → quote → `raise ApprovalRequired(metadata={"tool", "provider", "summary"})`. On the approved re-run it commits instead |
| Quote vs commit | `stub_apis.py`, `_book_fertiliser(req, commit)` | `commit=False` returns a quote (`state: QUOTE`); `commit=True` returns a booking id |
| Allow a paused result | `src/dss_single_agent/agent.py`, `build_agent` | `output_type=[str, DeferredToolRequests]` |
| Settle the last pause | `agent.py`, `settle_pending(session, user)` | takes `session.pending_approval`, clears it, returns `DeferredToolResults(approvals={id: True or ToolDenied(NOT_CONFIRMED)})` |
| Resume | `agent.py`, `run_turn` | `agent.iter(user, ..., deferred_tool_results=deferred)`: approved calls re-run; denied ones go to the model with the new message |
| Detect a new pause | `agent.py`, `run_turn` (`isinstance(output, DeferredToolRequests)`) | stores the call ids in `session.pending_approval`; output = `confirmation_request(output)` |
| Write the request | `agent.py`, `confirmation_request`, `_label`, `_value` | renders the quote (`quantityBags` → "Quantity bags", `COTTON` → "Cotton") + `CONFIRM_LINE` |
| Constants | `agent.py`, `CONFIRM_WORDS`, `CONFIRM_LINE`, `NOT_CONFIRMED` | the accepted words, the fixed line, what the model is told on a deny |
| State | `src/dss_single_agent/state.py`, `Session.pending_approval` | paused tool call ids; valid for the next message only |
| UI | `src/dss_single_agent/ui.py`, `app` | while a call is paused: **YES, confirm** / **Cancel** buttons, which send "YES" / "Cancel" as if typed |
| Prompt | `prompts/system.j2`, Rules | call the tool as soon as every value is known (don't ask "shall I book?" first); how to handle "Not done" |

The tool records `status: needs_confirmation` in the trace before raising, so the scenario check `result_status`
works on the paused turn.

### pydantic-ai pieces used

| Piece | Role here |
|---|---|
| `ApprovalRequired(metadata=...)` | raised inside the tool to pause; `metadata` carries the quote |
| `RunContext.tool_call_approved` | `True` when the call is the approved re-run |
| `DeferredToolRequests` | the run's output when it paused: `.approvals` (the paused `ToolCallPart`s), `.metadata` (by call id) |
| `DeferredToolResults(approvals={id: True \| ToolDenied(msg)})` | passed to the next run to settle the paused calls |
| `ToolDenied(message)` | the model sees `message` as the tool's result |

The paused call is not a suspended process. It stays in the message history (`session.history`) as a tool call
with no result. The next run settles it, so nothing needs to stay alive between messages.

---

## 4. Behaviour by reply (scenarios)

All in `scenarios.yaml` under the `fertiliser` and `confirm` tags: `uv run agent-scenarios --only fertiliser`.

| Farmer's reply to the request | Result | Scenario |
|---|---|---|
| `YES`, `yes`, `Confirm.` | booked | `fert-all-at-once`, `fert-one-per-turn`, … |
| `Ok go ahead` (not exact) | not booked; the request goes out again | `fert-confirm-not-exact` |
| `Make it 8 bags instead.` | not booked; new quote for 8 bags | `fert-confirm-change` |
| an unrelated question, then `YES` | the question is answered; the late YES gets a fresh request | `fert-confirm-late` |
| `No, cancel it.` | "Nothing has been booked." | `fert-confirm-decline` |

Result on 2026-11-26 (real network for the weather turn): 12/12.

---

## 5. Alternatives considered

| Option | Why not |
|---|---|
| Prompt only ("ask before booking") | the LLM decides consent; nothing stops a booking |
| `confirmed=true` argument + code guard (quoted earlier, same values) | stops a first-turn self-confirm, but any later message counted as agreement: the LLM still interpreted consent |
| LLM interprets the reply under deferred approval | removes self-approval, but "ok" / "yes but…" still depend on the model |
| **Deferred approval + exact YES in code (chosen)** | consent is decided by code; UI buttons and typed replies go through the same path |

---

## 6. Limits and next steps

- **Words:** `yes` and `confirm` only, English. Add Hindi words (e.g. `haan`) when languages come back.
- **Voice:** reuse the same check on the transcript; the read-back may need "say YES to confirm".
- **Labels:** the summary shows provider field names humanised ("Bag kg"). Real labels can come from the
  provider's response schema descriptions once `schema_api_url` exists.
- **Several paused calls in one turn** are settled together by one YES. Fine for one booking; revisit for
  multi-step workflows.
- **Session state is in memory.** A restart loses the pending call; the farmer gets a fresh request.
- **Which operations need confirmation** is a flag on the hand-written operation today. For generated tools it
  should come from the network convention (e.g. Beckn `confirm`, `support`), not from per-provider annotations.
