"""Printing a turn's trace, and checking a turn against a scenario's `expect`.

Shared by the REPL (`agent-repl`), the scenario runner (`agent-scenarios`) and the UI.
"""

from __future__ import annotations

import json
import re
from fnmatch import fnmatch
from typing import Any

from dss_single_agent.agent import TurnResult
from dss_single_agent.registry import get_path
from dss_single_agent.tools import STATIC_TOOLS

WIDTH = 78
# A reply "asks" if it has a question mark or a request for input.
ASKS = re.compile(r"\?|\b(which|please (tell|share|specify|let me know|confirm)|need to know|let me know|reply \W*yes)\b", re.IGNORECASE)
DIM, GREEN, RED, BOLD, RESET = "\033[2m", "\033[32m", "\033[31m", "\033[1m", "\033[0m"


def _short(value: Any, n: int = 110) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= n else text[: n - 1] + "…"


def _args(args: dict) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in args.items())


def _result_line(result: Any) -> str:
    if isinstance(result, dict) and result.get("status") == "ok" and "answer" in result:
        return f"{_short(result['answer'], 100)} [source: {result['source_id']}]"
    return _short(result)


def provider_calls(turn: TurnResult) -> list:
    return [c for c in turn.trace.calls if c.name not in STATIC_TOOLS]


def turn_stats(turn: TurnResult) -> dict[str, Any]:
    d = turn.trace.discover
    return {
        "steps": turn.steps,
        "llm_calls": turn.steps,
        "discover": sum(not x["cache_hit"] for x in d),
        "discover_cache_hits": sum(x["cache_hit"] for x in d),
        "latency_ms": round(turn.latency_ms),
        "ttft_ms": round(turn.ttft_ms) if turn.ttft_ms else None,
        "llm_ms": [round(x) for x in turn.trace.step_ms],
        "input_tokens": turn.input_tokens,
        "output_tokens": turn.output_tokens,
        "retries": turn.retries,
    }


def format_turn(turn: TurnResult, title: str = "") -> str:
    out = []
    if title:
        out.append(f"{BOLD}━━ {title} " + "━" * max(3, WIDTH - len(title) - 4) + RESET)
    out.append(f"{BOLD}USER{RESET}     {turn.user}")
    calls_by_step: dict[int, list] = {}
    for c in turn.trace.calls:
        calls_by_step.setdefault(c.step, []).append(c)
    for i in range(1, turn.steps + 1):
        offered = turn.trace.offered.get(i, [])
        llm = f"llm {turn.trace.step_ms[i - 1]:.0f} ms" if i - 1 < len(turn.trace.step_ms) else ""
        out.append(f"step {i:<3} {DIM}tools offered: {', '.join(offered)}   {llm}{RESET}")
        for c in calls_by_step.get(i, []):
            out.append(f"         → {c.name}({_short(_args(c.args), 150)})   {c.ms:.0f} ms")
            out.append(f"         {DIM}← {_result_line(c.result)}{RESET}")
        if i == turn.steps and not calls_by_step.get(i):
            out.append("         → final answer")
    if turn.error:
        out.append(f"{RED}ERROR    {turn.error}{RESET}")
    answer = turn.output.strip().replace("\n", "\n         ")
    out.append(f"{BOLD}ANSWER{RESET}   {answer}")
    s = turn_stats(turn)
    disc = f"discover={s['discover']}" + (f" ({s['discover_cache_hits']} cache hit)" if s["discover_cache_hits"] else "")
    out.append(
        f"{DIM}stats    steps={s['steps']}  {disc}  retries={s['retries']}  ttft={(s['ttft_ms'] or 0) / 1000:.1f}s  latency={s['latency_ms'] / 1000:.1f}s  "
        f"tokens={s['input_tokens'] / 1000:.1f}k in / {s['output_tokens'] / 1000:.1f}k out{RESET}"
    )
    if turn.trace_url:
        out.append(f"{DIM}langfuse {turn.trace_url}{RESET}")
    return "\n".join(out)


# --- checks -----------------------------------------------------------------------


def _as_list(v: Any) -> list:
    return v if isinstance(v, list) else [v]


def check(turn: TurnResult, expect: dict[str, Any]) -> list[tuple[str, bool, str]]:
    """[(label, passed, detail)] for each key in `expect`. Loose on purpose."""
    called = [c.tool_name for c in turn.tool_calls]
    pcalls = provider_calls(turn)
    capabilities = {x["capability"] for x in turn.trace.discover} | {c.capability for c in pcalls if c.capability}
    last = pcalls[-1].result if pcalls else None
    status = last.get("status") if isinstance(last, dict) else None
    results = []
    for key, want in expect.items():
        if key == "capability":
            ok = set(_as_list(want)) <= capabilities
            results.append((f"capability{_as_list(want)}", ok, f"got {sorted(capabilities)}"))
        elif key == "tools":
            for pat in want:
                results.append((f"tools[{pat}]", any(fnmatch(n, pat) for n in called), f"called {called}"))
        elif key == "not_tools":
            for pat in want:
                results.append((f"not_tools[{pat}]", not any(fnmatch(n, pat) for n in called), f"called {called}"))
        elif key == "attrs":
            # {path: expected} against what was sent to /select; "re:<regex>" matches any value at the path
            sent = [c.sent for c in pcalls if c.sent]
            hit = any(all(_matches(get_path(s, path), v) for path, v in want.items()) for s in sent)
            results.append((f"attrs{want}", hit, f"sent {sent}"))
        elif key == "max_steps":
            results.append((f"max_steps≤{want}", turn.steps <= want, f"steps={turn.steps}"))
        elif key == "answered":
            answered = status == "ok" and not turn.error
            results.append((f"answered={want}", answered == want, f"last provider status={status}"))
        elif key == "result_status":
            results.append((f"result_status={want}", status == want, f"got {status}"))
        elif key == "asks":
            asks = bool(ASKS.search(turn.output))
            results.append((f"asks={want}", asks == want, "reply asks" if asks else "reply doesn't ask"))
        elif key == "cites_source":
            cited = any(s in turn.output for s in turn.trace.sources) if turn.trace.sources else False
            results.append((f"cites_source={want}", cited == want, f"sources {turn.trace.sources}"))
        elif key == "not_says":
            hit = re.search(want, turn.output, re.IGNORECASE) is not None
            results.append((f"not_says[{want}]", not hit, "found in answer"))
        elif key == "says":
            hit = re.search(want, turn.output, re.IGNORECASE) is not None
            results.append((f"says[{want}]", hit, "not in answer"))
        else:
            results.append((f"unknown check {key}", False, ""))
    if turn.error:
        results.append(("no error", False, turn.error))
    return results


def _matches(values: list, want: Any) -> bool:
    if isinstance(want, str) and want.startswith("re:"):
        return any(re.search(want[3:], str(v), re.IGNORECASE) for v in values)
    return any(v == want or (isinstance(v, str) and isinstance(want, str) and v.lower() == want.lower()) for v in values)


def format_checks(results: list[tuple[str, bool, str]]) -> str:
    parts = []
    for label, ok, detail in results:
        parts.append(f"{GREEN}✓ {label}{RESET}" if ok else f"{RED}✗ {label} ({detail}){RESET}")
    return "checks   " + "  ".join(parts)
