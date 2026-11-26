"""Beckn `/discover` and `/select` over HTTP: DSS's mock network or the real one.

Envelopes are built here, in code; the LLM never sees them. The context fields follow what DSS sends
(src/dss/adapters/network/models.py):

    discover  senderId, receiverId = networkId = the network host, schemaContext; intent.filters on subjectCategories
    select    senderId, receiverId = the catalog's bppId, bppUri

Config (env): NETWORK_BASE_URL (both endpoints; e.g. http://127.0.0.1:9000/consumer),
NETWORK_SENDER_ID, NETWORK_HOST_ID.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

from .registry import Capability


class NetworkError(Exception):
    pass


def _ids() -> dict[str, str]:
    return {
        "messageId": str(uuid.uuid4()),
        "transactionId": str(uuid.uuid4()),
        "timestamp": datetime.now(tz=UTC).isoformat().replace("+00:00", "Z"),
    }


def build_discover_request(cap: Capability, sender_id: str, host_id: str) -> dict[str, Any]:
    intent: dict[str, Any] = {}
    if cap.pack.subject_category:
        intent["filters"] = {
            "type": "jsonpath",
            "expression": f'$.catalogs[*].resources[*] ? (@.resourceAttributes.subjectCategories[*] == "{cap.pack.subject_category}")',
        }
    context = {"version": "2.0.0", "action": "discover", "senderId": sender_id, "receiverId": host_id,
               "networkId": host_id, "schemaContext": [cap.schema_context], **_ids()}
    return {"context": context, "message": {"intent": intent}}


def build_select_request(catalog: dict, resource: dict, attributes: dict, sender_id: str) -> dict[str, Any]:
    provider = catalog.get("provider", {})
    context = {"version": "2.0.0", "action": "select", "senderId": sender_id, "receiverId": catalog.get("bppId"),
               "bppUri": catalog.get("bppUri"), **_ids()}
    return {
        "context": context,
        "message": {
            "contract": {
                "commitments": [
                    {
                        # The protocol requires a status on every commitment (as DSS sends it).
                        "status": {"descriptor": {"code": "DRAFT", "name": "Draft"}},
                        "resources": [{"id": resource["id"], "resourceAttributes": attributes, "quantity": {"count": 1}}],
                        "offer": {
                            "id": "offer:open-data",
                            "resourceIds": [resource["id"]],
                            "provider": {"id": provider.get("id"), "descriptor": {"name": provider.get("descriptor", {}).get("name")}},
                        },
                    }
                ]
            }
        },
    }


class Network:
    def __init__(self, base_url: str | None = None, timeout: float = 20.0):
        self.base_url = (base_url or os.environ.get("NETWORK_BASE_URL", "http://127.0.0.1:8078")).rstrip("/")
        self.sender_id = os.environ.get("NETWORK_SENDER_ID", "dss-single-agent")
        self.host_id = os.environ.get("NETWORK_HOST_ID", "oan")
        self.client = httpx.AsyncClient(timeout=timeout)

    async def discover(self, cap: Capability) -> list[dict]:
        """Catalogs that advertise resources of the capability's @type."""
        r = await self.client.post(f"{self.base_url}/discover", json=build_discover_request(cap, self.sender_id, self.host_id))
        if r.status_code != 200:
            raise NetworkError(f"/discover {r.status_code}: {r.text[:300]}")
        return (r.json().get("message") or {}).get("catalogs") or []

    async def select(self, catalog: dict, resource: dict, attributes: dict) -> dict | list[dict]:
        """The provider's answer: one resource's resourceAttributes, or a list when it answers with several
        (e.g. one per forecast day)."""
        r = await self.client.post(f"{self.base_url}/select", json=build_select_request(catalog, resource, attributes, self.sender_id))
        if r.status_code != 200:
            raise NetworkError(f"/select {r.status_code}: {r.text[:300]}")
        try:
            commitments = r.json()["message"]["contract"]["commitments"]
            answers = [res.get("resourceAttributes", {}) for c in commitments for res in c.get("resources", [])]
            if not answers:
                raise IndexError("no resources in the answer")
            return answers[0] if len(answers) == 1 else answers
        except (KeyError, IndexError, TypeError) as e:
            raise NetworkError(f"/select: unexpected answer shape ({e!r}): {r.text[:300]}") from e

    async def ping(self) -> bool:
        try:
            await self.client.post(f"{self.base_url}/discover", json={"context": {}, "message": {}})
            return True
        except httpx.HTTPError:
            return False

    async def aclose(self) -> None:
        await self.client.aclose()
