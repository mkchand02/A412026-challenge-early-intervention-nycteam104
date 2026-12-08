"""Offline checks for the First Milestones agent (local parquet backend, no LLM, no GCP).

Run:  A4I_BACKEND=local A4I_STATE=NY .venv312/bin/python tests/test_agent_offline.py
(or with pytest if installed).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["A4I_BACKEND"] = "local"
os.environ.setdefault("A4I_STATE", "NY")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import config, routing, tools  # noqa: E402
from agent.backend import get_backend  # noqa: E402
from agent.subagents import verify_recommended_route  # noqa: E402

BRONX_TRACT = "36005019700"


class _Ctx:
    def __init__(self, state):
        self.state = state


def test_graph_trace_matches_published_counts():
    out = tools.trace_breached_chains(2, 4)
    assert out["chains_traced"] == 44
    assert out["breached_all_lengths"] == 26
    assert out["chains_in_hop_range"] == 44


def test_router_never_exposes_audit_columns():
    out = tools.find_compliant_pathways(BRONX_TRACT, True, "Spanish", family_has_vehicle="no")
    assert "audit_" not in json.dumps(out)
    assert "audit_" not in json.dumps(tools.get_tract_context(BRONX_TRACT))
    assert "limited_english" not in json.dumps(out)


def test_recommended_routes_meet_hard_constraints():
    b = get_backend()
    prov = b.provider_index()
    out = tools.find_compliant_pathways(BRONX_TRACT, True, "Spanish", family_has_vehicle="no")
    routes = [out["recommended"], *out["alternatives"]]
    assert routes[0] is not None
    for r in routes:
        assert r["est_total_days"] <= config.CLOCK_DAYS
        for n in r["node_ids"]:
            assert prov.at[n, "accepts_medicaid"]
        for n in r["node_ids"][1:]:
            assert prov.at[n, "bilingual_services_listed"]
            assert prov.at[n, "part_c_vendor_enrolled"]
    assert out["rejected_summary"].get("over_45_days", 0) > 0


def test_impossible_request_escalates():
    # Fix the first hop to a clinic and demand a route; force everything over a tiny clock.
    old = config.CLOCK_DAYS
    try:
        config.CLOCK_DAYS = 10
        out = routing.find_compliant_pathways(get_backend(), BRONX_TRACT, True, "Spanish")
        assert out["recommended"] is None
        assert out["escalation"]["status"] == "NO_COMPLIANT_LOCAL_ROUTE"
    finally:
        config.CLOCK_DAYS = old


def test_bounce_hub_is_upstream_coordinator_not_flat_sort_decoy():
    out = tools.find_bounce_hubs()
    top = out["top_upstream_bounce_hub"]
    assert top["node_role"] == "Part_C_Intake_Coordinator"
    assert top["flat_table_median_internal_wait_days"] <= 9
    flat_ids = {f["provider_id"] for f in out["what_a_flat_waitlist_sort_points_at"]}
    assert top["provider_id"] not in flat_ids


def test_best_fix_beats_flat_sort_decoy():
    best = tools.simulate_hub_fix()["best_single_fix"]
    decoy = tools.simulate_hub_fix("SYN-PROV-NY-025")["results"][0]
    assert best["breaches_avoided"] > decoy["breaches_avoided"]


def test_aging_out_flag():
    out = tools.check_referral_packet(BRONX_TRACT, 34, "Spanish", True, "Expressive Speech/Language")
    assert out["child_profile"]["aging_out_urgent"] is True
    out = tools.check_referral_packet("3600501970", 20, "English", True, "Motor Milestone Delay")
    assert out["warnings"], "a 10-char GEOID must be flagged"


def test_route_guard_replaces_unverified_route():
    verified = [["SYN-PROV-NY-001", "SYN-PROV-NY-009", "SYN-PROV-NY-017", "SYN-PROV-NY-028"]]
    state = {
        "recommended_route": "blah\nRECOMMENDED_ROUTE: SYN-PROV-NY-004 -> SYN-PROV-NY-012 -> SYN-PROV-NY-016 -> SYN-PROV-NY-025",
        "verified_routes": verified,
        "verified_route_summaries": ["SYN-PROV-NY-001 -> ... (~37.8 days)"],
    }
    replaced = verify_recommended_route(_Ctx(state))
    assert replaced is not None and "SYN-PROV-NY-001 -> SYN-PROV-NY-009" in replaced.parts[0].text

    state["recommended_route"] = "ok\nRECOMMENDED_ROUTE: " + " -> ".join(verified[0])
    assert verify_recommended_route(_Ctx(state)) is None

    no_route = {"recommended_route": "RECOMMENDED_ROUTE: SYN-PROV-NY-001 -> SYN-PROV-NY-009",
                "verified_routes": [], "route_escalation": {"options": ["tele-assessment"]}}
    replaced = verify_recommended_route(_Ctx(no_route))
    assert "RECOMMENDED_ROUTE: NONE" in replaced.parts[0].text


def test_equity_audit_is_post_output_and_has_caveats():
    out = tools.equity_audit("SYN-PROV-NY-012")
    assert out["baseline"]["breached_over_45"]["episodes"] == 26
    assert out["with_fix"]["breaches_after"] < out["with_fix"]["breaches_before"]
    assert out["caveats"]


def test_diagrams():
    assert "graph LR" in tools.render_pathway_diagram(case_chain_id="CHAIN-NY-040")["mermaid"]
    assert "graph LR" in tools.render_pathway_diagram("SYN-PROV-NY-001 -> SYN-PROV-NY-009 -> SYN-PROV-NY-017")["mermaid"]


def test_point_in_tract_matches_every_tract_centroid():
    b = get_backend()
    t = b.tracts()
    assert all(b.tract_for_point(r.latitude, r.longitude) == r.census_tract_geoid for r in t.itertuples())


def test_resolve_home_tract_google_then_census_fallback():
    from unittest import mock

    from agent import geocode

    b = get_backend()
    row = b.tracts().set_index("census_tract_geoid").loc[BRONX_TRACT]
    hit = {"lat": float(row.latitude), "lng": float(row.longitude), "matched_address": "x", "precision": "ROOFTOP"}
    with mock.patch.dict(os.environ, {"GOOGLE_MAPS_API_KEY": "test"}):
        with mock.patch.object(geocode, "google_geocode", return_value=hit):
            out = geocode.resolve(b, "somewhere in the Bronx")
            assert out["geocoder"] == "google_maps_geocoding" and out["census_tract_geoid"] == BRONX_TRACT
        with mock.patch.object(geocode, "google_geocode", side_effect=geocode.GeocodeError("quota")), \
             mock.patch.object(geocode, "census_geocode", return_value={**hit, "census_tract_geoid": BRONX_TRACT}):
            out = geocode.resolve(b, "x")
            assert out["geocoder"] == "us_census_geocoder" and out["census_tract_geoid"] == BRONX_TRACT
        far = {"lat": 40.7580, "lng": -73.9855, "matched_address": "x", "precision": "ROOFTOP"}
        with mock.patch.object(geocode, "google_geocode", return_value=far):
            out = geocode.resolve(b, "x")
            assert out["in_loaded_tracts"] is False and out["nearest_loaded_tract_geoid"]
            assert "lat" not in out and "lng" not in out  # coordinates are not returned


def test_geocoding_can_be_disabled():
    from agent import geocode, prompts
    from agent.subagents import build_intake_agent

    old = config.GEOCODING_ENABLED
    try:
        config.GEOCODING_ENABLED = False
        intake = build_intake_agent()
        names = [getattr(t, "__name__", getattr(t, "name", "")) for t in intake.tools]
        assert "resolve_home_tract" not in names
        assert "resolve_home_tract" not in intake.instruction
        assert "resolve_home_tract" not in prompts.root_instruction(False)
        assert "disabled" in geocode.resolve(get_backend(), "1 Main St")["error"]

        config.GEOCODING_ENABLED = True
        names = [getattr(t, "__name__", getattr(t, "name", "")) for t in build_intake_agent().tools]
        assert "resolve_home_tract" in names
        assert "__" not in prompts.intake_instruction(True) + prompts.root_instruction(True)
    finally:
        config.GEOCODING_ENABLED = old


if __name__ == "__main__":
    failures = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(1 if failures else 0)
