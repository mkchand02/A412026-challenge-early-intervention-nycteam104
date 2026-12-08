"""Golden tests for the NY agent, run offline on the repo parquet files.

    cd agent && EI_BACKEND=local EI_USE_MCP=false python -m pytest tests -q

They pin the numbers the agent must reproduce live on BigQuery (AGENT_PLAN golden questions),
and check the guardrails. They do not prove the GQL runs on BigQuery: run
`python -m ny_ei_agent.smoke` in Cloud Shell for that.
"""

import os
import types

os.environ.setdefault("EI_BACKEND", "local")
os.environ.setdefault("EI_USE_MCP", "false")

import pytest  # noqa: E402

from ny_ei_agent import analysis, data, guards, tools  # noqa: E402

D = data.get_data()
CTX = types.SimpleNamespace(state={})
FIX_CLEARED = ["CHAIN-NY-004", "CHAIN-NY-008", "CHAIN-NY-020", "CHAIN-NY-024",
               "CHAIN-NY-028", "CHAIN-NY-040", "CHAIN-NY-044"]


def test_traps_and_counts():
    r = analysis.validate_data_traps(D)
    assert r["summary"] == {"chains": 44, "chains_3plus_hops": 35, "breached_over_45d": 26}
    assert r["all_passed"]
    values = " ".join(c["value"] for c in r["checks"])
    assert "89 of 89" in values and "534 rows" in values and "uncorrelated paths 14740" in values
    assert len(r["nsch_statewide_context"]) == 6


def test_breached_chains():
    r = analysis.breached_chains(D, 3, 5)
    assert r["breached_chains_total"] == 26
    assert r["hop_count_of_breaches"] == {"4": 26}
    assert r["days_range"] == [67, 77]
    assert r["child_days_over_limit"] == 690


def test_bounce_hubs_flat_vs_graph():
    r = analysis.bounce_hubs(D)
    top = r["graph_view_coordinators"][0]
    assert top["coordinator_id"] == "SYN-PROV-NY-012"
    assert (top["routed"], top["breached"], top["child_days_over_limit"]) == (11, 7, 194)
    assert top["flat_rank"] == 10 and top["median_internal_wait_days"] == 6
    split = {x["out_channel"]: (x["chains"], x["breached"]) for x in r["coordinator_outbound_channel_vs_breach"]}
    assert split == {"paper_fax": (26, 26), "ehr_electronic_portal": (18, 0)}
    assert r["flat_view_top5_by_waitlist"][0]["provider_id"] == "SYN-PROV-NY-016"


def test_simulate_fix():
    r = analysis.simulate_fix(D, "SYN-PROV-NY-012", "electronic_plus_precheck")
    assert (r["breached_before"], r["breached_after"]) == (7, 0)
    assert r["statewide_breached_after"] == 19
    assert r["over_limit_child_days_saved"] == 194.0
    assert r["cleared_chain_ids"] == FIX_CLEARED
    fax_only = analysis.simulate_fix(D, "SYN-PROV-NY-012", "electronic_intake")
    assert fax_only["breached_after"] == 7  # saves days, clears nothing


def test_route_demo_child():
    r = analysis.find_pathways(D, "SYN-PROV-NY-001", "36005019700", 22, True, True, False)
    rec = r["recommended"]
    assert rec["route"] == ["SYN-PROV-NY-001", "SYN-PROV-NY-009", "SYN-PROV-NY-017", "SYN-PROV-NY-027"]
    assert rec["expected_days"] == 35.8 and rec["hub_km"] == 0.8
    assert all(rec["checks"].values())
    assert r["flags"]["zero_vehicle"] and r["flags"]["vendor_far"] and not r["flags"]["age_out_risk"]
    assert rec["route"] not in [o["route"] for o in r["other_compliant"]]


def test_route_age_out_child():
    r = analysis.find_pathways(D, "SYN-PROV-NY-007", "36005019700", 31, True, True, False)
    assert r["compliant_found"]
    assert r["recommended"]["hub_id"] == "SYN-PROV-NY-019"  # only compliant hub, ~180 km
    assert r["flags"]["age_out_risk"] and r["flags"]["never_default_in_person"]
    rejected = {tuple(x["route"]) for x in r["rejected_alternatives"]}
    assert ("SYN-PROV-NY-007", "SYN-PROV-NY-011", "SYN-PROV-NY-015", "SYN-PROV-NY-025") in rejected


def test_route_never_reads_audit_columns():
    t = D.route_tract("36005019700")
    assert not any(k.startswith("audit_") for k in t)


def test_equity_audit():
    r = analysis.equity_audit(D, FIX_CLEARED)
    before = {g["status"]: g for g in r["before"]}
    assert before["Breached >45d"]["chains"] == 26 and before["Timely"]["chains"] == 18
    assert before["Breached >45d"]["poverty_pct"] == 21.8 and before["Timely"]["poverty_pct"] == 23.9
    county = {c["county_name"]: (c["breached_before"], c["breached_after"]) for c in r["by_county"]}
    assert county == {"Bronx County": (10, 8), "Delaware County": (5, 3), "St. Lawrence County": (11, 8)}


def test_tool_wrappers_write_state_and_validate_inputs():
    ctx = types.SimpleNamespace(state={})
    out = tools.find_compliant_pathways(ctx, "SYN-PROV-NY-001", "36005019700", 22, True, True, False)
    assert out["status"] == "success" and out["data_backend"] == "local"
    assert "brief_route" in ctx.state
    bad = tools.find_compliant_pathways(ctx, "clinic one", "36005019700", 22)
    assert bad["status"] == "error"
    assert tools.find_compliant_pathways(ctx, "SYN-PROV-NY-001", "36005019700", 40)["status"] == "error"
    tools.trace_chain_path(ctx, "CHAIN-NY-004")
    assert ctx.state["brief_paths"]["CHAIN-NY-004"]["chain_days"] == 72


@pytest.mark.parametrize(
    "sql,blocked",
    [
        ("SELECT * FROM a4i_early_intervention.acs_under5_tract_demographics", True),
        ("SELECT audit_black_share FROM x", True),
        ("DELETE FROM a4i_early_intervention.deidentified_part_c_referral_logs WHERE true", True),
        ("SELECT * FROM a4i_early_intervention.deidentified_part_c_referral_logs WHERE case_chain_id='CHAIN-NY-004'", False),
    ],
)
def test_mcp_guard(sql, blocked):
    tool = types.SimpleNamespace(name="bq_mcp_execute_sql")
    res = guards.block_audit_and_writes(tool, {"query": sql}, CTX)
    assert (res is not None) == blocked


def test_router_guard():
    tool = types.SimpleNamespace(name="pathway_router")
    assert guards.guard_router_request(tool, {"request": "22 months, Hispanic family"}, CTX)
    assert guards.guard_router_request(tool, {"request": "22 months, Spanish at home, Medicaid"}, CTX) is None


def test_gql_is_correlated_and_variable_length():
    q = data.gql_correlated_paths("a4i_early_intervention.ReferralGraph", "NY")
    assert "->{2,4}" in q and "COUNT(DISTINCT h.case_chain_id)" in q and "hop_sequence = 1" in q
    assert "HAVING" not in q
