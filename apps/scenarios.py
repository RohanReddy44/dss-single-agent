"""Fire the scripted scenarios at the agent, print every step, check expectations.

    uv run agent-scenarios                    # all scenarios
    uv run agent-scenarios --only weather     # by id or tag (comma-separated)
    uv run agent-scenarios --model openai-chat:dss-composer --repeat 3
    uv run agent-scenarios --quiet            # summary table only

Writes reports/<timestamp>.json and reports/<timestamp>.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import load_dotenv

from dss_single_agent.paths import ENV_FILE, REPORTS, SCENARIOS

load_dotenv(ENV_FILE)

from dss_single_agent import observability  # noqa: E402
from dss_single_agent import registry  # noqa: E402
from dss_single_agent.agent import DEFAULT_MODEL, build_agent, run_turn, seed_history  # noqa: E402
from dss_single_agent.state import Session  # noqa: E402
from dss_single_agent.network import Network  # noqa: E402
from apps.show import BOLD, GREEN, RED, RESET, check, format_checks, format_turn, provider_calls, turn_stats  # noqa: E402

SKILLS_TAG = "skills"  # or "no-skills"; set from --no-skills, tags every Langfuse trace


def select(scenarios: list[dict], only: str | None) -> list[dict]:
    if not only:
        return scenarios
    wanted = {w.strip() for w in only.split(",")}
    return [s for s in scenarios if s["id"] in wanted or wanted & set(s.get("tags", []))]


async def run_scenario(agent, net: Network, sc: dict, quiet: bool) -> dict:
    session = Session(context=dict(sc.get("context") or {}))
    session.history = seed_history(sc.get("history") or [])
    turns_out, passed = [], True
    total = len(sc["turns"])
    for i, t in enumerate(sc["turns"], 1):
        turn = await run_turn(agent, session, net, t["user"], label=f"{sc['id']} turn {i}", tags=["scenario", sc["id"], *sc.get("tags", []), SKILLS_TAG])
        results = check(turn, t.get("expect") or {})
        ok = all(r[1] for r in results)
        passed &= ok
        if not quiet:
            print(format_turn(turn, f"{sc['id']}  [turn {i}/{total}]"))
            if results:
                print(format_checks(results))
            print()
        turns_out.append({
            "user": t["user"],
            "output": turn.output,
            "trace_url": turn.trace_url,
            "error": turn.error,
            "stats": turn_stats(turn),
            "tool_calls": [
                {"step": c.step, "name": c.name, "args": c.args, "sent": c.sent, "ms": round(c.ms), "result": c.result}
                for c in turn.trace.calls
            ],
            "offered": turn.trace.offered,
            "checks": [{"check": label, "ok": ok_, "detail": d} for label, ok_, d in results],
            "provider_calls": len(provider_calls(turn)),
        })
    return {"id": sc["id"], "tags": sc.get("tags", []), "passed": passed, "turns": turns_out}


def summarize(runs: list[dict]) -> tuple[list[dict], str]:
    rows = []
    for r in runs:
        st = [t["stats"] for t in r["turns"]]
        rows.append({
            "scenario": r["id"], "rep": r["rep"], "pass": r["passed"], "turns": len(st),
            "steps": "/".join(str(s["steps"]) for s in st),
            "latency_s": "/".join(f"{s['latency_ms'] / 1000:.1f}" for s in st),
            "tokens_in": sum(s["input_tokens"] for s in st), "tokens_out": sum(s["output_tokens"] for s in st),
            "discover": sum(s["discover"] for s in st), "retries": sum(s["retries"] for s in st),
            "failed_checks": [c["check"] for t in r["turns"] for c in t["checks"] if not c["ok"]],
        })
    cols = ["scenario", "rep", "pass", "turns", "steps", "latency_s", "tokens_in", "tokens_out", "discover", "retries"]
    md = ["| " + " | ".join(cols) + " | failed checks |", "|" + "---|" * (len(cols) + 1)]
    for row in rows:
        cells = [("✓" if row[c] else "✗") if c == "pass" else str(row[c]) for c in cols]
        md.append("| " + " | ".join(cells) + " | " + ", ".join(row["failed_checks"]) + " |")
    return rows, "\n".join(md)


def aggregate(runs: list[dict]) -> dict:
    turns = [t["stats"] for r in runs for t in r["turns"]]
    lat = [t["latency_ms"] for t in turns]
    return {
        "scenarios_passed": f"{sum(r['passed'] for r in runs)}/{len(runs)}",
        "turns": len(turns),
        "steps_mean": round(statistics.mean(t["steps"] for t in turns), 2) if turns else 0,
        "latency_ms_p50": round(statistics.median(lat)) if lat else 0,
        "latency_ms_max": round(max(lat)) if lat else 0,
        "tokens_in_mean": round(statistics.mean(t["input_tokens"] for t in turns)) if turns else 0,
        "tokens_out_mean": round(statistics.mean(t["output_tokens"] for t in turns)) if turns else 0,
        "turns_with_retries": sum(t["retries"] > 0 for t in turns),
        "errors": sum(1 for r in runs for t in r["turns"] if t["error"]),
    }


async def _main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=str(SCENARIOS))
    ap.add_argument("--only")
    ap.add_argument("--model")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--no-skills", action="store_true", help="registry only: the agent infers requests from advertisements")
    a = ap.parse_args()

    model = a.model or os.environ.get("SINGLE_AGENT_MODEL", DEFAULT_MODEL)
    if model.startswith("openai") and not os.environ.get("OPENAI_API_KEY"):
        sys.exit("OPENAI_API_KEY is not set. Copy .env.example to .env and fill it in (see README).")

    net = Network()
    if not await net.ping():
        sys.exit(f"Network not reachable at {net.base_url} (NETWORK_BASE_URL). Start one:\n"
                 "  real network: kubectl port-forward -n <namespace> <network-adapter-pod> 9000:<adapter-port>\n"
                 "  mock network: cd ../decision-support-system && uv run --no-sync python -m tools.mock_network --port 8078\n"
                 "  (see README, Run)")

    scenarios = select(yaml.safe_load(Path(a.file).read_text())["scenarios"], a.only)
    if not scenarios:
        sys.exit(f"No scenarios match --only {a.only!r}")
    global SKILLS_TAG
    registry.use_skills(not a.no_skills)
    SKILLS_TAG = "no-skills" if a.no_skills else "skills"
    traced = observability.setup()
    agent = build_agent(model)
    print(f"{BOLD}model={model}  scenarios={len(scenarios)}  repeat={a.repeat}  skills={'off' if a.no_skills else 'on'}  langfuse={'on' if traced else 'off'}{RESET}\n")

    runs = []
    for rep in range(1, a.repeat + 1):
        for sc in scenarios:
            r = await run_scenario(agent, net, sc, a.quiet)
            r["rep"] = rep
            runs.append(r)
    await net.aclose()
    observability.flush()

    rows, md_table = summarize(runs)
    agg = aggregate(runs)
    print(f"{BOLD}Summary{RESET}")
    for row in rows:
        mark = f"{GREEN}✓{RESET}" if row["pass"] else f"{RED}✗{RESET}"
        fails = f"  {RED}{', '.join(row['failed_checks'])}{RESET}" if row["failed_checks"] else ""
        print(f"  {mark} {row['scenario']:<26} rep={row['rep']} steps={row['steps']:<7} latency={row['latency_s']:<13}"
              f" tok={row['tokens_in']}/{row['tokens_out']:<5} discover={row['discover']} retries={row['retries']}{fails}")
    print("  " + "  ".join(f"{k}={v}" for k, v in agg.items()))

    out = REPORTS
    out.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    meta = {"model": model, "skills": not a.no_skills, "only": a.only, "repeat": a.repeat, "at": stamp}
    (out / f"{stamp}.json").write_text(json.dumps({"meta": meta, "aggregate": agg, "summary": rows, "runs": runs}, indent=2, ensure_ascii=False, default=str))
    (out / f"{stamp}.md").write_text(
        f"# Scenario run {stamp}\n\nmodel `{model}`, skills {'off' if a.no_skills else 'on'}, only `{a.only}`, repeat {a.repeat}\n\n"
        + "\n".join(f"- {k}: {v}" for k, v in agg.items()) + "\n\n" + md_table + "\n"
    )
    print(f"\nreports/{stamp}.json  reports/{stamp}.md")


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
