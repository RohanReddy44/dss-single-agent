"""Time-to-first-token: DSS pipeline (POST /v1/turns, SSE) vs the single agent, same questions, same network.

    NETWORK_BASE_URL=http://127.0.0.1:9000/consumer NETWORK_SENDER_ID=... NETWORK_HOST_ID=... \\
      uv run agent-compare [--dss http://127.0.0.1:8077] [--only c-,f-mandi-switch]

Measured the same way on both sides, from sending the question:
- ttft   first answer text (DSS: first `claim.delta`, as DSS's own benchmark does; single agent: first streamed token)
- total  turn finished (DSS: `turn.completed` / `turn.failed`)

Scenarios: single questions (q-), complex ones (c-) and follow-up conversations (f-). Each runs once per app,
sequentially, alternating which app goes first; a fresh session per scenario.
The single agent runs in-process (no HTTP hop); DSS includes its HTTP/SSE layer (~ms).
Writes reports/compare-<timestamp>.json and .md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time
import uuid
from datetime import UTC, datetime

import httpx
from dotenv import load_dotenv

from dss_single_agent.paths import ENV_FILE, REPORTS

load_dotenv(ENV_FILE)

from dss_single_agent import observability  # noqa: E402
from dss_single_agent.agent import build_agent, run_turn  # noqa: E402
from dss_single_agent.network import Network  # noqa: E402
from dss_single_agent.state import Session  # noqa: E402

# Each scenario is one conversation; turns run in order in the same session (DSS: same sessionId, with the
# transcript resent in `input`, as a client app does; single agent: its Session history).
SCENARIOS = [
    # single questions
    {"id": "q-rain-pune", "turns": ["Will it rain in Pune tomorrow?"]},
    {"id": "q-forecast-nashik", "turns": ["What is the weather forecast for Nashik this week?"]},
    {"id": "q-temp-akola", "turns": ["What will be the temperature in Akola for the next few days?"]},
    {"id": "q-onion-pune", "turns": ["What is the onion price in Pune mandi today?"]},
    {"id": "q-whitefly", "turns": ["How do I control whitefly on cotton?"]},
    {"id": "q-wheat-seed", "turns": ["What is the seed rate for wheat?"]},
    # complex: two capabilities or two items in one question
    {"id": "c-rain-and-spray", "turns": ["Will it rain in Nashik in the next 3 days, and is it a good time to spray pesticide on my grapes?"]},
    {"id": "c-compare-prices", "turns": ["Compare the onion and maize prices at Pune mandi this week."]},
    {"id": "c-cotton-akola", "turns": ["I grow cotton in Akola. What's the weather this week, and how should I manage pink bollworm?"]},
    {"id": "c-maize-and-rain", "turns": ["What is the maize price in Pune, and will it rain there in the next few days?"]},
    # follow-ups
    {"id": "f-weather-day-place", "turns": ["Will it rain in Pune tomorrow?", "And the day after?", "What about Nashik?"]},
    {"id": "f-mandi-switch", "turns": ["What is the maize price in Pune mandi?", "And onion?", "Will it rain there this week?"]},
    {"id": "f-advisory-slot", "turns": ["How do I control whitefly?", "On my cotton crop."]},
    {"id": "f-advisory-chain", "turns": ["What is the seed rate for wheat?", "And what fertilizer should I apply for it?"]},
]


async def dss_turn(client: httpx.AsyncClient, base_url: str, question: str, session_id: str, history: list[dict]) -> dict:
    """One DSS turn. `history` is the transcript so far ([{role, text}]), resent as `input` like a client app."""
    transcript = [*history, {"role": "user", "text": question}]
    body = {
        "context": {"id": "api.dss.turn", "timestamp": datetime.now(UTC).isoformat(),
                    "sessionId": session_id, "transactionId": str(uuid.uuid4())},
        "message": {"input": [{"role": m["role"], "content": [{"type": "text", "text": m["text"]}]} for m in transcript],
                    "attributes": {"channel": "web", "sourceLanguage": "en", "targetLanguage": "en"}},
    }
    started = time.perf_counter()
    ttft = total = None
    status, text, event, data = None, [], None, None
    try:
        async with client.stream("POST", f"{base_url}/v1/turns", json=body, headers={"Accept": "text/event-stream"}, timeout=180) as r:
            if r.status_code != 200:
                return {"status": f"http_{r.status_code}", "ttft_ms": None, "total_ms": None, "answer": ""}
            async for line in r.aiter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    data = line[6:]
                elif line == "" and event and data:
                    msg = json.loads(data).get("message", {})
                    if event == "claim.delta":
                        if ttft is None:
                            ttft = (time.perf_counter() - started) * 1000
                        text += [c.get("text", "") for c in msg.get("content", []) if c.get("type") == "output_text_delta"]
                    elif event in ("turn.completed", "turn.failed"):
                        total = (time.perf_counter() - started) * 1000
                        status = (msg.get("outcome") or {}).get("status") or event
                        final = "".join(c.get("text", "") for c in msg.get("content", []) if c.get("type") == "output_text")
                        if final:
                            text = [final]
                    event = data = None
    except httpx.HTTPError as e:
        status = f"error_{type(e).__name__}"
    return {"status": status, "ttft_ms": ttft, "total_ms": total, "answer": "".join(text).strip()}


async def agent_turn(agent, net: Network, question: str, session: Session, label: str) -> dict:
    turn = await run_turn(agent, session, net, question, label=label, tags=["compare"])
    answered = any(isinstance(c.result, dict) and c.result.get("status") == "ok" for c in turn.trace.calls
                   if c.name not in ("discover", "resolve_location"))
    return {"status": "error" if turn.error else ("answered" if answered else "not_answered"),
            "ttft_ms": turn.ttft_ms, "total_ms": turn.latency_ms, "answer": turn.output.strip(),
            "steps": turn.steps, "llm_calls": turn.steps, "tokens_in": turn.input_tokens, "trace_url": turn.trace_url,
            "tools": [c.name for c in turn.trace.calls]}


def _fmt(ms: float | None) -> str:
    return f"{ms / 1000:.1f}s" if ms is not None else "–"


def _summary(values: list[float | None]) -> dict:
    v = [x for x in values if x is not None]
    return {"n": len(v), "median_ms": round(statistics.median(v)) if v else None,
            "mean_ms": round(statistics.mean(v)) if v else None, "max_ms": round(max(v)) if v else None}


async def _main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dss", default="http://127.0.0.1:8077")
    ap.add_argument("--only", help="scenario ids (or prefixes: q-, c-, f-), comma-separated")
    a = ap.parse_args()
    wanted = a.only.split(",") if a.only else None
    scenarios = [sc for sc in SCENARIOS if not wanted or any(sc["id"] == w or sc["id"].startswith(w) for w in wanted)]
    if "127.0.0.1:8078" in os.environ.get("NETWORK_BASE_URL", "127.0.0.1:8078"):
        print("warning: the single agent is pointed at the mock (NETWORK_BASE_URL unset); DSS may be on the real network")

    observability.setup()
    agent, net = build_agent(), Network()
    print(f"single agent: model={os.environ.get('SINGLE_AGENT_MODEL')} network={net.base_url}   DSS: {a.dss}\n")
    rows = []  # one per turn
    async with httpx.AsyncClient() as client:
        for n, sc in enumerate(scenarios, 1):
            order = ["dss", "agent"] if n % 2 else ["agent", "dss"]  # alternate who goes first
            per_app: dict[str, list[dict]] = {}
            for who in order:
                results, history, session, sid = [], [], Session(), str(uuid.uuid4())
                for i, q in enumerate(sc["turns"], 1):
                    if who == "dss":
                        r = await dss_turn(client, a.dss, q, sid, history)
                    else:
                        r = await agent_turn(agent, net, q, session, f"{sc['id']} turn {i}")
                    history += [{"role": "user", "text": q}, {"role": "assistant", "text": r["answer"] or "(no answer)"}]
                    results.append(r)
                per_app[who] = results
            print(f"━━ {sc['id']}")
            for i, q in enumerate(sc["turns"]):
                d, g = per_app["dss"][i], per_app["agent"][i]
                rows.append({"scenario": sc["id"], "turn": i + 1, "followup": i > 0, "question": q, "dss": d, "agent": g})
                print(f"  {i + 1}. {q}")
                print(f"     DSS          ttft {_fmt(d['ttft_ms']):>6}  total {_fmt(d['total_ms']):>6}  {d['status']:<12} {d['answer'][:150]!r}")
                print(f"     single agent ttft {_fmt(g['ttft_ms']):>6}  total {_fmt(g['total_ms']):>6}  {g['status']:<12} {g['answer'][:150]!r}")
    await net.aclose()
    observability.flush()

    def summarize(sel: list[dict]) -> dict:
        return {who: {"ttft": _summary([r[who]["ttft_ms"] for r in sel]), "total": _summary([r[who]["total_ms"] for r in sel])}
                for who in ("dss", "agent")}

    groups = {"all turns": rows, "single questions": [r for r in rows if r["scenario"].startswith("q-")],
              "complex questions": [r for r in rows if r["scenario"].startswith("c-")],
              "follow-up turns": [r for r in rows if r["followup"]]}
    summary = {name: summarize(sel) for name, sel in groups.items() if sel}
    print("\nsummary: time to first token, median (mean)          total, median")
    for name, sm in summary.items():
        d, g = sm["dss"], sm["agent"]
        print(f"  {name:<18} DSS {_fmt(d['ttft']['median_ms'])} ({_fmt(d['ttft']['mean_ms'])})   agent {_fmt(g['ttft']['median_ms'])} ({_fmt(g['ttft']['mean_ms'])})"
              f"      DSS {_fmt(d['total']['median_ms'])}  agent {_fmt(g['total']['median_ms'])}   n={len(groups[name])}")
    faster = sum(1 for r in rows if r["dss"]["ttft_ms"] and r["agent"]["ttft_ms"] and r["agent"]["ttft_ms"] < r["dss"]["ttft_ms"])
    both = sum(1 for r in rows if r["dss"]["ttft_ms"] and r["agent"]["ttft_ms"])
    print(f"  single agent had the faster first token on {faster}/{both} turns answered by both")

    REPORTS.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    (REPORTS / f"compare-{stamp}.json").write_text(json.dumps({"summary": summary, "rows": rows}, indent=2, ensure_ascii=False, default=str))
    md = ["| scenario | turn | question | DSS ttft | DSS total | agent ttft | agent total | DSS status | agent status |",
          "|---|---|---|---|---|---|---|---|---|"]
    md += [f"| {r['scenario']} | {r['turn']} | {r['question']} | {_fmt(r['dss']['ttft_ms'])} | {_fmt(r['dss']['total_ms'])} | "
           f"{_fmt(r['agent']['ttft_ms'])} | {_fmt(r['agent']['total_ms'])} | {r['dss']['status']} | {r['agent']['status']} |" for r in rows]
    answers = ["", "## Answers", ""]
    for r in rows:
        answers += [f"### {r['scenario']} turn {r['turn']}: {r['question']}", "", "**DSS:** " + (r["dss"]["answer"] or "_none_"), "",
                    "**Single agent:** " + (r["agent"]["answer"] or "_none_"), ""]
    (REPORTS / f"compare-{stamp}.md").write_text("# DSS vs single agent\n\n" + "\n".join(md) + "\n" + "\n".join(answers) + "\n")
    print(f"\nreports/compare-{stamp}.json  reports/compare-{stamp}.md")


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
