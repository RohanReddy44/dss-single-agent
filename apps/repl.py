"""Interactive REPL: ask the agent questions and watch every step.

    uv run agent-repl
    uv run agent-repl --lat 25.6 --lon 85.1        # with browser coordinates
    uv run agent-repl --model openai-chat:dss-composer

Commands: /reset (new session), /history (stored messages), /quit
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from dotenv import load_dotenv

from dss_single_agent.paths import ENV_FILE

load_dotenv(ENV_FILE)

from dss_single_agent import observability  # noqa: E402
from dss_single_agent import registry  # noqa: E402
from dss_single_agent.agent import build_agent, run_turn  # noqa: E402
from dss_single_agent.state import Session  # noqa: E402
from dss_single_agent.network import Network  # noqa: E402
from apps.show import format_turn  # noqa: E402


def _history(session: Session) -> None:
    for m in session.history:
        for p in m.parts:
            kind = type(p).__name__
            body = getattr(p, "content", None) or getattr(p, "args", None) or ""
            name = getattr(p, "tool_name", "")
            print(f"  {m.kind:<8} {kind:<16} {name} {str(body)[:140]}")


async def _main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model")
    ap.add_argument("--lat", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--no-skills", action="store_true")
    a = ap.parse_args()

    net = Network()
    if not await net.ping():
        sys.exit(f"Network not reachable at {net.base_url} (NETWORK_BASE_URL). Start one:\n"
                 "  real network: kubectl port-forward -n <namespace> <network-adapter-pod> 9000:<adapter-port>\n"
                 "  mock network: cd ../decision-support-system && uv run --no-sync python -m tools.mock_network --port 8078\n"
                 "  (see README, Run)")
    registry.use_skills(not a.no_skills)
    traced = observability.setup()
    agent = build_agent(a.model)
    context = {k: v for k, v in {"lat": a.lat, "lon": a.lon}.items() if v is not None}
    session = Session(context=dict(context))
    print(f"model={agent.model.model_name if hasattr(agent.model, 'model_name') else agent.model}  session={session.id}  context={context or '-'}  langfuse={'on' if traced else 'off'}")
    print("Type a question. /reset, /history, /quit")
    n = 0
    while True:
        try:
            line = (await asyncio.to_thread(input, "\n> ")).strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line in ("/quit", "/exit"):
            break
        if line == "/reset":
            session, n = Session(context=dict(context)), 0
            print(f"new session {session.id}")
            continue
        if line == "/history":
            _history(session)
            continue
        n += 1
        turn = await run_turn(agent, session, net, line, label=f"repl turn {n}", tags=["repl"])
        print(format_turn(turn, f"session {session.id}  [turn {n}]"))
    await net.aclose()
    observability.flush()


def main() -> None:
    asyncio.run(_main())


if __name__ == "__main__":
    main()
