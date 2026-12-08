"""Offline checks for the fixes built on Shu's agent (Coca test run + review findings).

Run:  A4I_BACKEND=local A4I_BQ_MCP_ENABLED=false python -m pytest tests -q
"""

from __future__ import annotations

import os
import sys
import types
from pathlib import Path

os.environ["A4I_BACKEND"] = "local"
os.environ.setdefault("A4I_STATE", "NY")
os.environ.setdefault("A4I_BQ_MCP_ENABLED", "false")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import mcp, prompts, queries, routing, subagents, tools  # noqa: E402

BRONX = "36005019700"


# ----------------------------------------------------------------------------- golden numbers (Shu's model)
def test_golden_numbers():
    t = tools.trace_breached_chains(2, 4)
    assert (t["chains_traced"], t["breached_all_lengths"]) == (44, 26)
    top = tools.find_bounce_hubs()["top_upstream_bounce_hub"]
    assert top["provider_id"] == "SYN-PROV-NY-012"
    assert (top["chains_routed"], top["breached_chains"], top["child_days_over_45"]) == (11, 7, 194)
    best = tools.simulate_hub_fix()["best_single_fix"]
    assert (best["provider_id"], best["breaches_before"], best["breaches_after"]) == ("SYN-PROV-NY-012", 7, 2)
    r = tools.find_compliant_pathways(BRONX, True, "Spanish", "SYN-PROV-NY-001", True, "no", 22)
    assert r["recommended"]["route"] == "SYN-PROV-NY-001 -> SYN-PROV-NY-009 -> SYN-PROV-NY-017 -> SYN-PROV-NY-028"
    assert r["recommended"]["est_total_days"] == 37.8
    r = tools.find_compliant_pathways(BRONX, True, "Spanish", "SYN-PROV-NY-007", True, "no", 31)
    assert r["recommended"]["node_ids"][2] == "SYN-PROV-NY-019"


# ----------------------------------------------------------------------------- review findings
def test_every_bigquery_query_is_filtered_to_the_state():
    for sql in (queries.PROVIDERS_SQL, queries.HANDOFFS_SQL, queries.AGENCIES_SQL, queries.DISTANCES_SQL,
                queries.TRACT_FOR_POINT_SQL, queries.tracts_sql(False), queries.tracts_sql(True)):
        assert "state_code = 'NY'" in sql, sql
    assert "origin.state_code = 'NY'" in queries.traced_chains_gql(2, 4)
    assert "clinic.state_code = 'NY'" in queries.candidate_paths_gql(3)


def test_network_auditor_mcp_cannot_reach_tract_demographics():
    tool = types.SimpleNamespace(name="execute_sql")
    g = mcp.readonly_no_audit_guard
    assert g(tool, {"query": "SELECT * FROM a4i_early_intervention.acs_under5_tract_demographics"}, None)
    assert g(tool, {"query": "SELECT * FROM a4i_early_intervention.nsch_developmental_screening_survey"}, None)
    assert g(tool, {"query": "DELETE FROM a4i_early_intervention.deidentified_part_c_referral_logs"}, None)
    assert g(tool, {"query": "SELECT * FROM a4i_early_intervention.deidentified_part_c_referral_logs"}, None) is None
    assert mcp._read_only_tool(types.SimpleNamespace(name="execute_sql"))
    assert not mcp._read_only_tool(types.SimpleNamespace(name="insert_rows"))


def test_graph_query_is_returned():
    assert "GRAPH" in tools.trace_breached_chains()["graph_query"]
    assert "GRAPH" in tools.find_compliant_pathways(BRONX, True, "Spanish", "SYN-PROV-NY-001")["graph_query"]


# ----------------------------------------------------------------------------- Coca run fixes
def test_intake_name_pronouns_and_symptom_mismatch():
    out = tools.check_referral_packet(BRONX, 22, "Spanish", True, "Motor Milestone Delay", "", "no",
                                      child_name="Coca", symptoms="only says 3 words, no babbling")
    p = out["child_profile"]
    assert p["refer_to_child_as"] == "Coca" and p["pronouns"].startswith("they/them")
    assert any("sounds like Expressive Speech/Language" in w for w in out["warnings"])
    assert p["clinic_auto_selected"] and p["referring_clinic"]["provider_id"] == "SYN-PROV-NY-004"
    assert any("nearest screening clinic" in w for w in out["warnings"])
    ok = tools.check_referral_packet(BRONX, 22, "Spanish", True, "Expressive Speech/Language", symptoms="only says 3 words")
    assert not any("mismatch" in w for w in ok["warnings"])


def test_intake_missing_fields_become_one_question():
    out = tools.check_referral_packet(BRONX, None, "", None, "")
    assert not out["packet_complete"]
    assert out["ask_next"].startswith("Could you tell me") and "home_language" in out["ask_next"]


def test_router_says_when_it_picked_the_clinic():
    r = tools.find_compliant_pathways(BRONX, True, "Spanish", "", True, "no", 22)
    assert r["inputs"]["clinic_auto_selected"] and r["recommended"]["node_ids"][0] == "SYN-PROV-NY-004"
    assert any("nearest screening clinic" in w for w in r["warnings"])


def test_router_warnings_transport_and_estimates():
    r = tools.find_compliant_pathways(BRONX, True, "Spanish", "SYN-PROV-NY-001", True, "no", 22)
    assert any("breached 45 days in 6 of its 11 past chains" in w for w in r["warnings"])
    assert "not a promise" in r["recommended"]["estimate_basis"]
    t = r["transport"]
    assert t["eval_hub_km"] == r["recommended"]["eval_hub_km"] and t["therapy_vendor_km"] == r["recommended"]["therapy_vendor_km"]
    assert "not a family trip" in t["therapy_vendor_meaning"] and "one trip" in t["eval_hub_meaning"]


def test_rejection_counts_add_up():
    for clinic in ("SYN-PROV-NY-001", "SYN-PROV-NY-007", ""):
        r = tools.find_compliant_pathways(BRONX, True, "Spanish", clinic, True, "no", 22)
        assert r["candidates_evaluated"] == r["compliant_count"] + r["rejected_count"]
        assert sum(r["rejected_summary"].values()) >= r["rejected_count"]
        assert r["rejection_how_to_read"].startswith(f"{r['candidates_evaluated']} candidate routes")
        if r["rejected_with_more_than_one_reason"]:
            assert "more than one check" in r["rejection_how_to_read"]


def test_failed_routing_clears_verified_routes():
    ctx = types.SimpleNamespace(state={"verified_routes": [["old"]]})
    tools.find_compliant_pathways(BRONX, True, "Spanish", "SYN-PROV-NY-001", tool_context=ctx)
    assert ctx.state["verified_routes"]
    tools.find_compliant_pathways("99999999999", True, "Spanish", tool_context=ctx)
    assert ctx.state["verified_routes"] == []


def test_hop_tables_for_the_dev_ui():
    rec = tools.find_compliant_pathways(BRONX, True, "Spanish", "SYN-PROV-NY-001")["recommended"]
    d = tools.render_pathway_diagram(rec["route"])
    assert d["hop_table_markdown"].startswith("| Hop |") and d["total_days"] == rec["est_total_days"]
    c = tools.render_pathway_diagram(case_chain_id="CHAIN-NY-004")
    assert "BOUNCE" in c["hop_table_markdown"] and "OVER" in c["verdict"] and c["mermaid"]


def test_family_note_never_mentions_fees():
    for text, bad in (("Services may be on a sliding scale.", "sliding"),
                      ("Los servicios pueden tener una escala móvil según sus ingresos.", "escala móvil"),
                      ("You may owe a co-pay for therapy.", "co-pay")):
        out = subagents.scrub_fee_language("Step 2. " + text + " Step 3.")
        assert bad not in out.lower() and ("free" in out or "gratuitos" in out)
    assert subagents.scrub_fee_language("No fees here.") == "No fees here."


def test_prompts():
    every = prompts.ROOT + prompts.INTAKE + prompts.ROUTER + prompts.AUDITOR + prompts.EQUITY + prompts.COMMS
    assert "honesty" not in every.lower()
    for p in (prompts.INTAKE, prompts.ROUTER, prompts.AUDITOR, prompts.EQUITY):
        assert "100% synthetic" not in p  # only the root mentions it, once
    assert "once" in prompts.ROOT.lower() and "synthetic" in prompts.ROOT
    assert "free to every family" in prompts.RULES and "they/them" in prompts.RULES
    assert "sliding scale" in prompts.COMMS  # as a prohibition
    assert "hop_table_markdown" in prompts.ROUTER


def test_agent_wiring():
    from agent import agent

    comms = [t.agent for t in agent.root_agent.tools if t.agent.name == "family_comms"][0]
    router = [t.agent for t in agent.root_agent.tools if t.agent.name == "pathway_router"][0]
    assert comms.after_model_callback is subagents.fix_fee_language
    assert router.after_agent_callback is subagents.verify_recommended_route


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
