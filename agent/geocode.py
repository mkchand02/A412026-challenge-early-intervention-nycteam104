"""Resolve a home address or place name to a census tract GEOID.

Path A (preferred): Google Maps Geocoding API -> lat/lng -> point-in-tract lookup
against the same acs_under5_tract_demographics.tract_geom the agent routes on
(BigQuery ST_CONTAINS, or a WKB ray-cast offline).
Path B (fallback): US Census Geocoder (public domain, no key), which returns the
tract GEOID directly; street addresses only.

Privacy: the address is sent to the geocoding service and is not logged, stored
in session state or returned. Coordinates are discarded after the lookup (this
also follows Google's terms against caching geocodes). Use synthetic or landmark
addresses in demos.
"""

from __future__ import annotations

import logging
import os
import struct

import requests

from . import config

log = logging.getLogger(__name__)

GOOGLE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
CENSUS_URL = "https://geocoding.geo.census.gov/geocoder/geographies/onelineaddress"
TIMEOUT_S = 10
_HEADERS = {"User-Agent": "first-milestones-agent/1.0"}


class GeocodeError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- providers
def google_geocode(address: str, api_key: str) -> dict:
    """Path A. Returns {lat, lng, matched_address}."""
    params = {"address": address, "key": api_key, "components": "country:US", "region": "us"}
    r = requests.get(GOOGLE_URL, params=params, headers=_HEADERS, timeout=TIMEOUT_S)
    r.raise_for_status()
    body = r.json()
    status = body.get("status")
    if status != "OK" or not body.get("results"):
        raise GeocodeError(f"Google Geocoding status {status}: {body.get('error_message', 'no results')}")
    top = body["results"][0]
    loc = top["geometry"]["location"]
    return {
        "lat": float(loc["lat"]),
        "lng": float(loc["lng"]),
        "matched_address": top.get("formatted_address", ""),
        "precision": top["geometry"].get("location_type", ""),
    }


def census_geocode(address: str) -> dict:
    """Path B. Returns {lat, lng, matched_address, census_tract_geoid}."""
    params = {
        "address": address,
        "benchmark": "Public_AR_Current",
        "vintage": "Current_Current",
        "layers": "Census Tracts",
        "format": "json",
    }
    r = requests.get(CENSUS_URL, params=params, headers=_HEADERS, timeout=TIMEOUT_S)
    r.raise_for_status()
    matches = r.json().get("result", {}).get("addressMatches", [])
    if not matches:
        raise GeocodeError("Census Geocoder found no match (it needs a street address, not a place name)")
    m = matches[0]
    tracts = m.get("geographies", {}).get("Census Tracts", [])
    return {
        "lat": float(m["coordinates"]["y"]),
        "lng": float(m["coordinates"]["x"]),
        "matched_address": m.get("matchedAddress", ""),
        "census_tract_geoid": str(tracts[0]["GEOID"]).zfill(11) if tracts else None,
    }


# ----------------------------------------------------------------------------- offline WKB point-in-polygon
def _read_polygons(wkb: bytes) -> list[list[list[tuple[float, float]]]]:
    """Parse 2D WKB (Polygon / MultiPolygon / GeometryCollection) into polygons of rings."""
    polygons: list = []

    def geom(off: int) -> int:
        endian = "<" if wkb[off] == 1 else ">"
        gtype = struct.unpack_from(endian + "I", wkb, off + 1)[0] % 1000
        off += 5
        if gtype == 1:  # Point
            return off + 16
        if gtype == 2:  # LineString
            n = struct.unpack_from(endian + "I", wkb, off)[0]
            return off + 4 + 16 * n
        if gtype == 3:  # Polygon
            nrings = struct.unpack_from(endian + "I", wkb, off)[0]
            off += 4
            rings = []
            for _ in range(nrings):
                n = struct.unpack_from(endian + "I", wkb, off)[0]
                off += 4
                pts = struct.unpack_from(endian + "d" * (2 * n), wkb, off)
                rings.append(list(zip(pts[0::2], pts[1::2])))
                off += 16 * n
            polygons.append(rings)
            return off
        if gtype in (4, 5, 6, 7):  # Multi* / GeometryCollection
            n = struct.unpack_from(endian + "I", wkb, off)[0]
            off += 4
            for _ in range(n):
                off = geom(off)
            return off
        raise ValueError(f"Unsupported WKB geometry type {gtype}")

    geom(0)
    return polygons


def _in_ring(x: float, y: float, ring: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def point_in_wkb(lng: float, lat: float, wkb: bytes) -> bool:
    for rings in _read_polygons(wkb):
        if rings and _in_ring(lng, lat, rings[0]) and not any(_in_ring(lng, lat, h) for h in rings[1:]):
            return True
    return False


# ----------------------------------------------------------------------------- orchestration
def resolve(b, address: str) -> dict:
    """Address/place name -> tract GEOID among the loaded tracts, Google first then Census."""
    if not config.GEOCODING_ENABLED:
        return {"error": "Address lookup is disabled (A4I_GEOCODING_ENABLED=false). Ask for the 11-digit tract GEOID."}
    address = (address or "").strip()
    if not address:
        return {"error": "Provide a home address or place name."}

    attempts, hit, source = [], None, None
    key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    if key:
        try:
            hit, source = google_geocode(address, key), "google_maps_geocoding"
        except Exception as e:  # noqa: BLE001
            attempts.append(f"Google Geocoding failed: {e}")
    else:
        attempts.append("Google Geocoding skipped: GOOGLE_MAPS_API_KEY not set")
    if hit is None:
        try:
            hit, source = census_geocode(address), "us_census_geocoder"
        except Exception as e:  # noqa: BLE001
            attempts.append(f"Census Geocoder failed: {e}")
    if hit is None:
        return {"error": "Could not geocode the address.", "attempts": attempts,
                "hint": "Ask for a full street address with city and ZIP, or the 11-digit tract GEOID."}

    loaded = set(b.tracts()["census_tract_geoid"])
    # Point-in-tract against our own tract_geom keeps the GEOID consistent with routing data.
    tract = b.tract_for_point(hit["lat"], hit["lng"])
    census_geoid = hit.get("census_tract_geoid")
    if tract is None and census_geoid in loaded:
        tract = census_geoid

    out = {
        "geocoder": source,
        "matched_address": hit["matched_address"],
        "in_loaded_tracts": tract is not None,
        "census_tract_geoid": tract,
        "fallback_notes": attempts,
        "privacy": "Address and coordinates are not stored; only the tract GEOID is returned.",
    }
    if tract is None:
        near = b.nearest_tract(hit["lat"], hit["lng"])
        out.update(
            actual_census_tract_geoid=census_geoid,
            nearest_loaded_tract_geoid=near["census_tract_geoid"],
            nearest_loaded_tract_km=round(near["km"], 1),
            note=(
                f"The address is outside the {len(loaded)} {config.STATE} tracts loaded for this demo. "
                "Confirm with the coordinator before routing on the nearest loaded tract."
            ),
        )
    if hit.get("precision") == "APPROXIMATE":
        out["warning"] = "Google returned an approximate location (area, not a street address). Confirm the address."
    return out
