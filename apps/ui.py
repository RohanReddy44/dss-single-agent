"""Streamlit chat UI: the browser equivalent of the REPL (repl.py).

    uv run agent-ui
    uv run agent-ui     (or: uv run streamlit run apps/ui.py)

Each turn runs in its own `asyncio.run(...)` with a fresh `Network()` (httpx's
AsyncClient is bound to the loop that created it). The `Session` (history +
discovery cache) lives in `st.session_state`, so follow-ups work.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

# Absolute imports: `streamlit run <file>` executes this as a script, not as part of the package.
from dss_single_agent.paths import ENV_FILE

load_dotenv(ENV_FILE)

import streamlit as st  # noqa: E402

from dss_single_agent import observability, registry  # noqa: E402
from dss_single_agent.agent import DEFAULT_MODEL, TurnResult, build_agent, run_turn  # noqa: E402
from dss_single_agent.network import Network  # noqa: E402
from apps.show import turn_stats  # noqa: E402
from dss_single_agent.state import Session  # noqa: E402

START_CMDS = (
    "# real network (keep running):\n"
    "kubectl port-forward -n <namespace> <network-adapter-pod> 9000:<adapter-port>\n"
    "# or the DSS mock:\n"
    "cd ../decision-support-system && uv run --no-sync python -m tools.mock_network --port 8078"
)


# --- turn logic (no Streamlit; callable from a plain script) ------------------------


async def _ping() -> tuple[bool, str]:
    net = Network()
    try:
        return await net.ping(), net.base_url
    finally:
        await net.aclose()


async def _turn(agent: Any, session: Session, user: str, label: str, on_text: Any = None) -> TurnResult:
    net = Network()
    try:
        return await run_turn(agent, session, net, user, label=label, tags=["ui"], on_text=on_text)
    finally:
        await net.aclose()


def ask(agent: Any, session: Session, user: str, label: str = "ui turn", on_text: Any = None) -> TurnResult:
    """Run one turn synchronously on a fresh event loop + Network, then flush Langfuse.
    `on_text(chunk)` is called as the answer streams in."""
    turn = asyncio.run(_turn(agent, session, user, label, on_text))
    observability.flush()
    return turn


# --- rendering ------------------------------------------------------------------------


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def render_trace(turn: TurnResult) -> None:
    s = turn_stats(turn)
    disc = f"{s['discover']}" + (f" (+{s['discover_cache_hits']} cache hit)" if s["discover_cache_hits"] else "")
    with st.expander("trace", expanded=False):
        st.caption(
            f"steps {s['steps']} · first token {(s['ttft_ms'] or 0) / 1000:.1f}s · latency {s['latency_ms'] / 1000:.1f}s · "
            f"tokens {s['input_tokens'] / 1000:.1f}k in / {s['output_tokens'] / 1000:.1f}k out · "
            f"discover {disc} · retries {s['retries']}"
        )
        if turn.trace_url:
            st.markdown(f"[Langfuse trace]({turn.trace_url})")
        calls_by_step: dict[int, list] = {}
        for c in turn.trace.calls:
            calls_by_step.setdefault(c.step, []).append(c)
        for i in range(1, turn.steps + 1):
            llm = f" · llm {turn.trace.step_ms[i - 1]:.0f} ms" if i - 1 < len(turn.trace.step_ms) else ""
            st.markdown(f"**step {i}**{llm}")
            st.caption("tools offered: " + (", ".join(turn.trace.offered.get(i, [])) or "-"))
            calls = calls_by_step.get(i, [])
            for c in calls:
                cap = f" · {c.capability}" if c.capability else ""
                st.markdown(f"`{c.name}` · {c.ms:.0f} ms{cap}")
                left, right = st.columns(2)
                left.caption("args")
                left.code(_json(c.args), language="json")
                right.caption("result")
                right.code(_json(c.result), language="json")
                if c.sent:
                    st.caption("sent to /select")
                    st.code(_json(c.sent), language="json")
            if i == turn.steps and not calls:
                st.caption("→ final answer")


def render_answer(turn: TurnResult) -> None:
    if turn.error:
        st.error(turn.error)
    st.markdown(turn.output or "_(no answer)_")
    render_trace(turn)


# --- app ------------------------------------------------------------------------------


@st.cache_resource
def _observability() -> bool:
    return observability.setup()


def _new_session() -> None:
    st.session_state.session = Session()
    st.session_state.messages = []  # [{"role": "user", "content": str} | {"role": "assistant", "turn": TurnResult}]


def _float(text: str) -> float | None:
    try:
        return float(text) if text.strip() else None
    except ValueError:
        st.sidebar.warning(f"not a number: {text!r}")
        return None


def app() -> None:
    st.set_page_config(page_title="DSS single agent", layout="wide")
    traced = _observability()
    if "session" not in st.session_state:
        _new_session()

    with st.sidebar:
        st.header("Settings")
        model = st.text_input("model", value=os.environ.get("SINGLE_AGENT_MODEL", DEFAULT_MODEL)).strip()
        st.caption("browser coordinates (optional)")
        lat, lon = _float(st.text_input("lat", placeholder="25.6")), _float(st.text_input("lon", placeholder="85.1"))
        skills = st.toggle("skills on", value=True)
        if st.button("New conversation", width="stretch"):
            _new_session()
        ok, base_url = asyncio.run(_ping())
        if not ok:
            st.error(f"Network not reachable at {base_url} (NETWORK_BASE_URL). Start one:")
            st.code(START_CMDS, language="bash")
        st.caption(f"session {st.session_state.session.id} · langfuse {'on' if traced else 'off'}")

    if st.session_state.get("skills") != skills:
        registry.use_skills(skills)
        st.session_state.skills = skills
    if st.session_state.get("model") != model:
        st.session_state.agent = build_agent(model or None)
        st.session_state.model = model

    session: Session = st.session_state.session
    session.context = {k: v for k, v in {"lat": lat, "lon": lon}.items() if v is not None}

    st.title("DSS single agent")
    for m in st.session_state.messages:
        with st.chat_message(m["role"]):
            if m["role"] == "user":
                st.markdown(m["content"])
            else:
                render_answer(m["turn"])

    prompt = st.chat_input("Ask about weather, mandi prices, crop advisory…")
    if session.pending_approval and not prompt:  # a booking waits for the farmer: same as typing YES / cancel
        yes, no, _ = st.columns([1, 1, 4])
        if yes.button("YES, confirm", type="primary"):
            prompt = "YES"
        elif no.button("Cancel"):
            prompt = "Cancel"
    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)
        n = sum(m["role"] == "user" for m in st.session_state.messages)
        with st.chat_message("assistant"):
            live = st.empty()
            live.markdown("_thinking…_")
            streamed: list[str] = []

            def show(chunk: str) -> None:
                streamed.append(chunk)
                live.markdown("".join(streamed) + " ▌")

            turn = ask(st.session_state.agent, session, prompt, label=f"ui turn {n}", on_text=show)
            live.empty()
            render_answer(turn)
        st.session_state.messages.append({"role": "assistant", "turn": turn})


def main() -> None:
    """Console script `agent-ui`: `streamlit run` this file (extra args are passed through)."""
    from streamlit.web import cli

    sys.argv = ["streamlit", "run", str(Path(__file__).resolve()), "--runner.magicEnabled=false", *sys.argv[1:]]
    sys.exit(cli.main())


if __name__ == "__main__":
    from streamlit import runtime

    app() if runtime.exists() else main()
