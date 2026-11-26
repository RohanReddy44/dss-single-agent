"""resolve_location for v0: a small gazetteer from config/gazetteer.yaml."""

from __future__ import annotations

import math
from typing import Any

import yaml

from .paths import CONFIG

GAZETTEER: dict[str, list[dict]] = yaml.safe_load((CONFIG / "gazetteer.yaml").read_text(encoding="utf-8"))

_SUFFIXES = (" district", " area", " city", " town", " village")


def _key(place: str) -> str:
    key = place.strip().lower().split(",")[0].strip()
    for suffix in _SUFFIXES:
        key = key.removesuffix(suffix)
    return key.strip()


def resolve(place: str) -> dict[str, Any]:
    """{"status": "ok", ...} | {"status": "ambiguous", candidates} | {"status": "unknown"}.

    A qualifier after a comma ("Aurangabad, Bihar") picks among candidates.
    """
    hits = GAZETTEER.get(_key(place), [])
    if len(hits) > 1 and "," in place:
        qualifier = place.split(",", 1)[1].strip().lower()
        hits = [h for h in hits if qualifier in h["label"].lower()] or hits
    if not hits:
        return {"status": "unknown", "place": place, "note": "Place not found. Ask the farmer for a nearby district or town."}
    if len(hits) > 1:
        return {"status": "ambiguous", "place": place, "candidates": [h["label"] for h in hits]}
    return {"status": "ok", "place": hits[0]["label"], "lat": hits[0]["lat"], "lon": hits[0]["lon"]}


def nearest(lat: float, lon: float, max_km: float = 60.0) -> dict[str, Any] | None:
    """The gazetteer place closest to a point, if within `max_km` (for browser coordinates -> a place name)."""
    best, best_km = None, max_km
    for places in GAZETTEER.values():
        for p in places:
            km = _km(lat, lon, p["lat"], p["lon"])
            if km <= best_km:
                best, best_km = p, km
    return {"place": best["label"], "km": round(best_km)} if best else None


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))
