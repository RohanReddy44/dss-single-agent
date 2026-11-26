"""discover -> generated tool -> select for any capability, no LLM.

    uv run python smoke_network.py weather '{"location":{"geo":{"type":"Point","coordinates":[77.056016,20.748005]}}}'
    uv run python smoke_network.py mandi '{"market":{"marketCode":"9001"},"supportedCommodities":[{"code":"24"}]}' resource:mandi-price:market:9001
    uv run python smoke_network.py advisory   # just print the generated tool

Prints the generated tool (name, description, schema), then calls it with the given attributes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace

from dotenv import load_dotenv

from dss_single_agent.paths import ENV_FILE

from dss_single_agent.network import Network
from dss_single_agent.registry import CAPABILITIES
from dss_single_agent.state import Deps, Session, Trace
from dss_single_agent.tools import _offers, provider_tools


async def _main(capability: str, attributes: str | None, resource_id: str | None) -> None:
    net = Network()
    try:
        cap = CAPABILITIES[capability]
        session = Session()
        session.discovered[capability] = _offers(cap, await net.discover(cap))
        for tool in provider_tools(session.discovered):
            print(f"── tool {tool.name}\n{tool.description}\n\nschema: {json.dumps(tool.function_schema.json_schema)}\n")
            if attributes is None:
                continue
            offer = session.discovered[capability][0]
            ctx = SimpleNamespace(deps=Deps(session, net, Trace()), run_step=1)
            result = await tool.function(ctx, resource_id=resource_id or offer.resources[0]["id"], attributes=json.loads(attributes))
            print("result:", json.dumps(result, ensure_ascii=False)[:800])
    finally:
        await net.aclose()


def main() -> None:
    load_dotenv(ENV_FILE)
    args = sys.argv[1:] + [None, None, None]
    asyncio.run(_main(args[0] or "weather", args[1], args[2]))


if __name__ == "__main__":
    main()
