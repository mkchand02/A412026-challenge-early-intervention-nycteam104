"""
Google ADK (Agent Development Kit) Function Tools for Challenge 04:
DDS Early Intervention & Developmental Screening Triage.

All tool functions use primitive parameter annotations and return structured dicts
compatible with `google.adk.agents.Agent` and Gemini function calling.
"""

from pathlib import Path
import sys
from typing import Any, Dict

# Ensure project root is importable when launched via `adk web` or `adk run`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent_engine import (
    build_iso_gql_for_track,
    compute_outreach_priorities,
    generate_caregiver_action_note,
    run_post_output_equity_audit,
    traverse_routing_property_graph,
)
from sample_data import (
    NEIGHBORHOOD_DEMOGRAPHICS,
    PROVIDER_NODES,
    QUARTERLY_GRAPH_AUDIT,
)


def route_child_referral_45d(
    geoid: str = "93706",
    age_months: int = 20,
    language: str = "Spanish",
    medicaid_mco: str = "CalViva Medicaid MCO",
    disciplines_csv: str = "Developmental,SLP",
    require_home_visit: bool = False,
    elapsed_days: int = 0,
    child_label: str = "Mateo G.",
) -> Dict[str, Any]:
    """Finds <=45-day IDEA Part C evaluation routes from a neighborhood using the referral property graph.

    Args:
        geoid: 5-digit neighborhood ZCTA (e.g. '93706' West Fresno, '93640' Mendota, '93701' Central Fresno, '93648' Parlier, '93662' Selma, '93638' Madera, '93619' North Clovis).
        age_months: Child age in months (0 to 36 for IDEA Part C).
        language: Primary family language ('Spanish' or 'English').
        medicaid_mco: Specific Medicaid plan ('CalViva Medicaid MCO', 'Anthem Medi-Cal MCO', 'Health Net Medi-Cal', 'Medi-Cal FFS', or 'Commercial').
        disciplines_csv: Comma-separated evaluation disciplines needed (e.g. 'Developmental,SLP', 'Developmental,SLP,Autism ADOS', 'Developmental,SLP,PT').
        require_home_visit: True if family has no vehicle, lives in a rural area, or needs a mobile home evaluation.
        elapsed_days: Days already elapsed on the 45-day federal clock (0 to 44).
        child_label: Child's first name and initial for the caregiver note.

    Returns:
        Dictionary containing the recommended <=45-day route, warm-handoff coordinator contact,
        eliminated bounce traps, executed BigQuery ISO GQL query, equity audit, and caregiver note.
    """
    disciplines = [d.strip() for d in disciplines_csv.split(",") if d.strip()]
    if "Developmental" not in disciplines:
        disciplines.insert(0, "Developmental")

    state = {
        "active_track": "track_1_referral",
        "child_label": child_label,
        "age_months": age_months,
        "geoid": geoid,
        "language": language,
        "medicaid_mco": medicaid_mco,
        "disciplines": disciplines,
        "require_home_visit": require_home_visit,
        "elapsed_days": elapsed_days,
    }

    graph_res = traverse_routing_property_graph(state)
    nb = graph_res["neighborhood"]
    rec = graph_res["recommended_route"]
    backup = graph_res["backup_route"]
    equity = run_post_output_equity_audit(state, rec, nb)
    note = generate_caregiver_action_note(state, rec, nb)
    iso_gql = build_iso_gql_for_track(
        "track_1_referral", state, graph_res["origin_clinic"]["node_id"]
    )

    eliminated = [
        {
            "evaluator_name": p["evaluator_name"],
            "projected_ifsp_days": p["projected_ifsp_days"],
            "reasons_blocked": p["failures"] or ["Exceeds 45-day SLA"],
            "flat_directory_mirages": p["mirages"],
        }
        for p in graph_res["all_graph_paths"]
        if not p["clears_45d"]
    ]

    return {
        "status": "success",
        "query_parameters": state,
        "neighborhood_demographics": nb,
        "recommended_45d_route": rec,
        "backup_warm_swap_route": backup,
        "broken_unassisted_chain": graph_res["broken_comparison_chain"],
        "eliminated_bounce_traps": eliminated,
        "post_output_equity_audit": equity,
        "caregiver_action_note": note,
        "executed_bigquery_iso_gql": iso_gql,
    }


def audit_regional_bottleneck_hub(min_hops: int = 2, max_hops: int = 4) -> Dict[str, Any]:
    """Audits 2-to-4-hop regional referral chains in the BigQuery Property Graph to find the #1 bottleneck hub.

    Args:
        min_hops: Minimum referral chain hops to inspect (default 2).
        max_hops: Maximum referral chain hops to inspect (default 4).

    Returns:
        Dictionary identifying the regional bounce hub breaking the 45-day mandate, bounce loop counts,
        structural fix, executed ISO GQL query, and Post-Output Equity Audit across poverty/language strata.
    """
    dummy_state = {
        "geoid": "93706",
        "language": "Spanish",
        "medicaid_mco": "CalViva Medicaid MCO",
        "disciplines": ["Developmental", "SLP"],
        "require_home_visit": False,
        "elapsed_days": 0,
    }
    iso_gql = build_iso_gql_for_track("track_2_audit", dummy_state, "clinic-clinica-sierra")
    top_hub = QUARTERLY_GRAPH_AUDIT["bottleneck_hub_ranking"][0]

    return {
        "status": "success",
        "hop_window": f"{min_hops}..{max_hops}",
        "quarter_label": QUARTERLY_GRAPH_AUDIT["quarter_label"],
        "total_referrals": QUARTERLY_GRAPH_AUDIT["total_referrals"],
        "overall_45d_compliance_pct": QUARTERLY_GRAPH_AUDIT["overall_45d_compliance_pct"],
        "total_45d_breaches": QUARTERLY_GRAPH_AUDIT["total_45d_breaches"],
        "primary_bottleneck_hub_to_fix_first": top_hub,
        "all_ranked_bottlenecks": QUARTERLY_GRAPH_AUDIT["bottleneck_hub_ranking"],
        "equity_strata_impact": QUARTERLY_GRAPH_AUDIT["equity_strata"],
        "executed_bigquery_iso_gql": iso_gql,
    }


def rank_outreach_screening_neighborhoods(top_n: int = 5) -> Dict[str, Any]:
    """Ranks neighborhoods for community developmental screening days by Under-5 Poverty and Screening Gaps.

    Joins Census ACS Under-5 Poverty and Spanish LEP rates with statewide Part C screening deficits
    and pre-pairs each site with verified <=45-day evaluator capacity so screening surges do not bounce.

    Args:
        top_n: Number of top-priority neighborhoods to return (default 5).

    Returns:
        Dictionary of ranked outreach target neighborhoods with paired <=45-day evaluators and contacts.
    """
    ranked = compute_outreach_priorities()
    dummy_state = {
        "geoid": "93640",
        "language": "Spanish",
        "medicaid_mco": "CalViva Medicaid MCO",
        "disciplines": ["Developmental", "SLP"],
        "require_home_visit": True,
        "elapsed_days": 0,
    }
    iso_gql = build_iso_gql_for_track("track_3_outreach", dummy_state, "clinic-mendota-rural")
    return {
        "status": "success",
        "statewide_screening_benchmark_pct": 28.0,
        "priority_sites": ranked[: max(1, min(top_n, len(ranked)))],
        "executed_bigquery_iso_gql": iso_gql,
    }


def lookup_neighborhood_and_providers(search_query: str = "") -> Dict[str, Any]:
    """Looks up specific neighborhood Census demographics or provider credentials, queues, and contacts.

    Args:
        search_query: Optional ZCTA (e.g. '93706'), neighborhood name ('Mendota'), or provider name ('Valley Oak', 'Valle Unido'). Leave empty to list all.

    Returns:
        Matching neighborhood profiles and provider graph nodes (showing flat directory claims vs live ground truth).
    """
    q = search_query.strip().lower()
    matched_nbs = [
        n
        for n in NEIGHBORHOOD_DEMOGRAPHICS
        if not q
        or q in n["geoid"].lower()
        or q in n["neighborhood_name"].lower()
        or q in n["county"].lower()
        or q in n["rural_status"].lower()
    ]
    matched_provs = [
        p
        for p in PROVIDER_NODES
        if not q
        or q in p["node_id"].lower()
        or q in p["node_name"].lower()
        or q in p["node_type"].lower()
        or any(q in g for g in p.get("served_geoids", []))
    ]
    return {
        "status": "success",
        "query": search_query,
        "matched_neighborhoods": matched_nbs or NEIGHBORHOOD_DEMOGRAPHICS,
        "matched_provider_nodes": matched_provs or PROVIDER_NODES,
    }


ADK_TOOLS = [
    route_child_referral_45d,
    audit_regional_bottleneck_hub,
    rank_outreach_screening_neighborhoods,
    lookup_neighborhood_and_providers,
]
