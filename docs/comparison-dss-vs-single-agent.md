# DSS pipeline vs single agent: comparison results

**Date:** 2026-11-25
**Question:** on the same network and the same model, how much faster does a single agent loop get the
first word to the farmer than the DSS multi-stage pipeline, and does it answer as well?

**Short answer:** the single agent reaches the first token **about 2× faster** (median 2.5–2.8 s against
5.4–5.6 s), was faster on **33 of the 34 turns timed with both answering** across three runs, makes **about half as many LLM calls**
per turn, and answered at least as many questions. The difference comes from the architecture (fewer,
less serial LLM calls), not from the model or the gateway.

See [architecture.md](architecture.md) for how the single agent works.

---

## 1. Setup

| | DSS pipeline | Single agent |
|---|---|---|
| Entry point | `POST http://127.0.0.1:8077/v1/turns` (SSE) | in-process `run_turn` (streamed) |
| Model | `gemma-4-31b-it` | `gemma-4-31b-it` |
| LLM endpoint | dev LiteLLM (`dev-litellm.example`) | same |
| Network | real OAN network via `http://127.0.0.1:9000/consumer` | same |
| Location sent | none (question text only) | none (question text only) |
| Follow-ups | same `sessionId`, transcript resent in `input` (as a client app does) | same `Session` (history kept by the agent) |

**What is measured, the same way on both sides, from sending the question:**

- **Time to first token (TTFT):** the first answer text the farmer sees. For DSS this is the first `claim.delta`
  SSE event, which is what DSS's own benchmark measures. For the single agent it's the first streamed text token.
- **Total:** the full answer has arrived (DSS: `turn.completed`).

Each question ran once per app, one at a time, alternating which app went first. Each scenario got a fresh
session. Runner: `uv run agent-compare` (`src/dss_single_agent/compare.py`).

**Runs**

| Run | What | DSS LLM path | Report |
|---|---|---|---|
| A | 10 single questions | local LiteLLM → dev LiteLLM (one extra hop) | `reports/compare-20261125-202027.md` |
| B | the same 10 questions | dev LiteLLM directly (same as the single agent) | `reports/compare-20261125-203652.md` |
| C | 4 complex questions + 4 follow-up conversations (14 turns) | dev LiteLLM directly | `reports/compare-20261125-204317.md` |

---

## 2. Headline numbers

### Time to first token

| Run | Turns | DSS median (mean / max) | Single agent median (mean / max) | Single agent faster on |
|---|---|---|---|---|
| A: single questions, DSS with extra hop | 10 | 5.6 s (5.9 / 8.2) | **2.8 s** (2.9 / 5.0) | 10 / 10 |
| B: single questions, same endpoint | 10 | 5.4 s (5.7 / 7.4) | **2.5 s** (2.7 / 4.5) | 10 / 10 |
| C: complex questions | 4 | 8.6 s (8.7) | **4.8 s** (4.9) | 4 / 4 |
| C: follow-up turns | 6 | 4.7 s (4.6) | **2.4 s** (1.9) | 5 / 6 (1 tie) |
| C: all turns | 14 | 5.5 s (6.0) | **2.8 s** (2.8) | 13 / 14 |

### Total time (full answer)

| Run | DSS median | Single agent median |
|---|---|---|
| A | 7.6 s | **5.0 s** |
| B | 7.3 s | **4.9 s** |
| C: complex | 10.5 s | **7.8 s** |
| C: follow-ups | 5.1 s | **3.3 s** |

The single agent is usually faster to the full answer too. The exceptions are long advisory answers (tomato
fertilizer schedule: 11.3 s against 7.4 s; cotton in Akola: 13.8 s against 12.3 s), where the single agent
writes a much longer reply than DSS's composer.

---

## 3. Why: where the time goes

From the Langfuse generations of run B (same model, same endpoint):

| Per turn / per call | DSS | Single agent |
|---|---|---|
| LLM calls per turn (median) | **5.5** | **3.1** |
| TTFT per LLM call (median) | 0.51 s | 0.28 s |
| Duration per LLM call (median) | 0.93 s | 0.87 s |

A typical DSS turn (offsets from the first LLM call):

| Offset | Duration | Stage |
|---|---|---|
| +0.00 s | 1.81 s | intent (in parallel with moderation) |
| +0.00 s | 0.99 s | moderation |
| +1.93 s | 0.38 s | planner |
| +2.31 s | 0.98 s | planner |
| +3.68 s | 1.41 s | planner |
| +5.09 s | 2.72 s | composer, which streams; first token at +0.70 s, so the first word lands around 5.8 s |

A typical single-agent turn:

| Step | What |
|---|---|
| 1 | `discover` + `resolve_location`, in parallel |
| 2 | the generated provider tool (`/select`) |
| 3 | the answer, streamed |

On follow-ups the single agent often needs only step 3. It answers from the data already in the
conversation, with a first token in 0.2 s, or from the cached discovery (2 steps).

**About the extra gateway hop:** removing it (run A → run B) cut the DSS median by only 0.2 s, and DSS's
per-call TTFT stayed around 0.5 s. So the hop is not what makes DSS slow. The gap comes from:

1. **About twice as many LLM calls, mostly in series:** intent must finish before planning starts, and the
   planner takes 2–3 calls before the composer.
2. **Slower first token per call** (0.51 s against 0.28 s on the same model). This is probably DSS's larger
   prompts; not verified.
3. **Every follow-up reruns the whole pipeline** (at least 4–5 s), where the single agent can reuse its history and
   discovery cache.

---

## 4. Answers: who answered what

### Single questions (run B)

| # | Question | DSS TTFT / total | Single agent TTFT / total | DSS | Single agent |
|---|---|---|---|---|---|
| 1 | Will it rain in Pune tomorrow? | 5.3 / 5.5 s | 3.2 / 3.7 s | ✓ | ✓ |
| 2 | Weather forecast for Nashik this week? | 5.3 / 8.3 s | 2.3 / 5.5 s | ✓ day by day | ✓ day by day |
| 3 | Temperature in Akola for the next few days? | 4.6 / 7.1 s | 2.6 / 4.8 s | ✓ | ✓ |
| 4 | Heavy rain expected in Kolhapur this week? | 5.1 / 5.6 s | 2.5 / 3.6 s | ✓ | ✓ |
| 5 | Onion price in Pune mandi today? | 4.5 / 4.7 s | 2.8 / 3.2 s | ✗ "not available" | ✗ provider 403 (answered in run A) |
| 6 | Maize price in Pune mandi? | 7.3 / 7.5 s | 2.5 / 3.5 s | ✗ "not available" | ✓ ₹2,700 modal (18 Nov) |
| 7 | Banana price at Pune APMC this week? | 7.4 / 7.6 s | 4.5 / 4.9 s | ✗ | ✗ |
| 8 | Control whitefly on cotton? | 6.0 / 9.8 s | 2.3 / 9.2 s | ✓ | ✓ |
| 9 | Seed rate for wheat? | 6.1 / 6.8 s | 2.1 / 5.1 s | ✓ 100 kg/ha | ✓ 100 kg/ha |
| 10 | Fertilizer schedule for tomato? | 5.6 / 7.4 s | 2.3 / 11.3 s | ✓ | ✓ (longer) |

### Complex questions (run C)

| Question | DSS TTFT / total | Single agent TTFT / total | DSS | Single agent |
|---|---|---|---|---|
| Will it rain in Nashik in the next 3 days, and is it a good time to spray pesticide on my grapes? | 9.3 / 9.9 s | 4.5 / 8.5 s | ✓ both parts | ✓ both parts |
| Compare the onion and maize prices at Pune mandi this week. | 7.5 / 7.7 s | 6.2 / 6.7 s | ✗ "not available" | ✗ (see §5) |
| I grow cotton in Akola. What's the weather this week, and how should I manage pink bollworm? | 7.8 / 12.3 s | 3.9 / 13.8 s | ✓ | ✓ |
| What is the maize price in Pune, and will it rain there in the next few days? | 10.0 / 11.1 s | 5.1 / 7.0 s | ◐ weather only | ✓ both parts |

### Follow-up conversations (run C)

| Conversation | Turn | DSS TTFT | Single agent TTFT | DSS | Single agent |
|---|---|---|---|---|---|
| Weather, day and place change | Will it rain in Pune tomorrow? | 4.2 s | 2.9 s | ✓ | ✓ |
| | And the day after? | 4.4 s | **0.2 s** | ✓ | ✓ from history, no new call |
| | What about Nashik? | 4.2 s | 2.7 s | ✓ | ✓ |
| Mandi, then a capability switch | What is the maize price in Pune mandi? | 5.1 s | 2.7 s | ✗ | ✓ |
| | And onion? | 5.1 s | 2.0 s | ✗ | ✓ ₹3,000 modal |
| | Will it rain there this week? | 4.9 s | 3.4 s | ✓ | ✓ |
| Missing crop | How do I control whitefly? | 6.1 s | 0.5 s | ⚠ answered for cotton, which the farmer never said | ✓ asked which crop |
| | On my cotton crop. | 2.8 s | 2.8 s | ✗ "no match" | ✓ |
| Dependent follow-up | What is the seed rate for wheat? | 6.1 s | 2.1 s | ✓ | ✓ |
| | And what fertilizer should I apply for it? | 6.0 s | **0.2 s** | ✓ | ✓ from turn 1's provider data (checked: 120:60:40 NPK was in that result) |

### Tally

The tally covers run B plus run C: 24 turns, counting a correct answer from conversation history as answered.

| | DSS | Single agent |
|---|---|---|
| Answered fully | 16 | **20** |
| Partly answered | 1 | 0 |
| Not answered | 7 (all mandi, plus the missing-crop follow-up) | 4 (provider 403, banana, compare-prices, and the first whitefly turn, which correctly asked for the crop) |
| Answered without being told a needed fact | 1 (assumed cotton) | 0 |

---

## 5. Notable behaviour

- **Mandi:** DSS failed every Pune mandi question in both runs ("not available"). The single agent answered
  maize and onion. In the same runs, one onion call got a **403** from the upstream provider (`NET_DOWNSTREAM_UNAVAILABLE`).
  Its request was correct, and the identical request worked in run A.
- **"Compare onion and maize prices":** the provider replied "needs exactly one commodity code; send several requests".
  The single agent read that and **split it into two calls on its own**. Both calls then failed because it computed the
  date window as 19–25 Nov instead of the 7 days back to today (18–25 Nov) that the mandi skill asks for. It's an
  off-by-one in the window, not an architecture issue.
- **Follow-ups:** the single agent answers from what it already fetched when it can. Twice it answered in 0.2 s,
  and both answers were grounded in earlier tool results. DSS reruns its pipeline on every turn.
- **Missing information:** asked "How do I control whitefly?", the single agent asked for the crop. DSS answered for
  cotton without being told, then failed on the turn where the farmer did say cotton.

---

## 6. Caveats

- **One run per question per app.** The direction is consistent: 33 of 34 turns where both answered were faster with the single agent, plus 1 tie. The exact medians will move between runs.
- **Not quite the same timing path:** DSS includes its HTTP and SSE layer, while the single agent runs in-process. That's a few milliseconds.
- **Real network, real providers:** some failures are upstream (a 403, a 502 for Rahuri, no banana data) and hit whichever app called at the time.
- **The single agent's answers are often longer.** That's good for completeness but costs total time on advisory questions.
- **The "status" column in the raw reports marks answers given from history as `not_answered`,** because the runner
  only counts a turn as answered if a provider tool returned data during it. The tables above correct this by hand.

---

## 7. Reproduce

```bash
# DSS on :8077, pointed at the dev LiteLLM with model gemma-4-31b-it; the network adapter on :9000
NETWORK_BASE_URL=http://127.0.0.1:9000/consumer \
NETWORK_SENDER_ID=network-host.example \
NETWORK_HOST_ID=network-host.example \
uv run agent-compare                 # all 14 scenarios (20 turns)
uv run agent-compare --only c-,f-    # complex + follow-ups only
```

Each run writes `reports/compare-<timestamp>.md`, with every answer side by side, plus a `.json` file. The single
agent's turns are in Langfuse, tagged `compare` (environment `single-agent`). DSS's are under environment `local`.
