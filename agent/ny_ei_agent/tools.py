"""ADK function tools (the "tool you built" requirement).

Each tool:
  * runs genuine GQL over the property graph (through data.py) plus SQL lookups,
  * returns a JSON-friendly dict with the numbers the agent must quote,
  * writes a render payload into session state (keys brief_*) for the custom UI.

Tool -> agent mapping (enforced in agent.py):
  validate_data_traps              root
  find_compliant_pathways          pathway_router      (never sees audit_* data)
  trace_breached_chains,
  trace_chain_path,
  rank_bounce_hubs, simulate_fix   network_auditor
  equity_audit                     equity_auditor      (the only reader of audit_*)
"""

from __future__ import annotations

import logging
from typing import Optional

from google.adk.tools import ToolContext

from . import analysis, config
from .data import get_data, valid_chain_id, valid_provider_id, valid_tract

log = logging.getLogger(__name__)

SYNTHETIC_NOTE = (
    "Providers (SYN-PROV-*), agencies (SYN-PARTC-*) and referral chains are 100% synthetic. "
    "Tract figures are real US Census ACS data."
)


def _wrap(name: str, fn, tool_context: Optional[ToolContext], state_key: Optional[str] = None) -> dict:
    data = get_data()
    try:
        result = fn(data)
    except ValueError as e:  # bad input from the model: tell it what is wrong
        return {"status": "error", "error": str(e)}
    except Exception as e:  # BigQuery / graph failures: report, do not invent
        log.exception("tool %s failed", name)
        return {"status": "error", "error": f"{type(e).__name__}: {e}", "hint": "Say which tool failed and continue."}
    if isinstance(result, dict) and "error" in result:
        return {"status": "error", **result}
    out = {"status": "success", "data_backend": data.name, "synthetic_note": SYNTHETIC_NOTE, **result}
    gql = data.last_queries("gql", 1)
    if gql:
        out["executed_gql"] = gql[0]
    if tool_context is not None and state_key:
        tool_context.state[state_key] = result
    return out


def validate_data_traps(tool_context: ToolContext) -> dict:
    """Checks the three data traps and the synthetic-data rules before any analysis.

    Confirms: limited_english_rate is 0.0 in every tract (unusable); NSCH screening data is
    6 statewide strata (a join on state_code multiplies tract rows by 6); the graph
    traversal is correlated on case_chain_id (expects 44 chains, 35 with 3+ hops,
    26 over 45 days); every provider id is synthetic. Also returns the statewide NSCH
    screening rates as context (never per neighborhood).

    Returns:
        dict with summary counts, one entry per trap (value, caught, what_we_do),
        all_passed, and nsch_statewide_context.
    """
    return _wrap("validate_data_traps", analysis.validate_data_traps, tool_context, "brief_checks")


def trace_breached_chains(tool_context: ToolContext, min_hops: int = 3, limit: int = 10) -> dict:
    """Lists historical referral chains that took more than 45 days, using a variable-length
    -{2,4}-> graph traversal where every hop belongs to the same child (case_chain_id).

    Args:
        min_hops: Only chains with at least this many handoffs (2 to 4). Default 3.
        limit: Maximum chains to list, longest first. Default 10.

    Returns:
        dict with breached_chains_total, hop counts, days range, child-days over the limit,
        and rows with chain_id, days, fax hops, bounces, coordinator, first eval hub,
        age at referral, and a hop_trail like "004 -[paper_fax 12d]-> 012 | ...".
    """
    min_hops = max(2, min(int(min_hops), 4))
    limit = max(1, min(int(limit), 44))
    return _wrap(
        "trace_breached_chains",
        lambda d: analysis.breached_chains(d, min_hops, limit),
        tool_context,
        "brief_breached",
    )


def trace_chain_path(tool_context: ToolContext, chain_id: str) -> dict:
    """Traces one child's full referral path hop by hop (for the on-screen route rail).

    Args:
        chain_id: A case chain id such as "CHAIN-NY-004".

    Returns:
        dict with each hop (from, to, role, channel, days, cumulative days, bounce flag),
        total days, whether it went over 45 days, and a one-line rail.
    """
    def run(d):
        cid = valid_chain_id(chain_id)
        res = analysis.chain_path(d, cid)
        if tool_context is not None and "hops" in res:
            paths = dict(tool_context.state.get("brief_paths") or {})
            paths[cid] = res
            tool_context.state["brief_paths"] = paths
        return res

    return _wrap("trace_chain_path", run, tool_context)


def rank_bounce_hubs(tool_context: ToolContext) -> dict:
    """Compares the flat spreadsheet view with the graph view to find bounce hubs.

    Flat view: providers sorted by active_waitlist_count. Graph view: for each intake
    coordinator, how many of the chains it received breached 45 days, how many of those
    left it by paper fax, the child-days over the limit, and which eval hubs it fed.
    Also returns the outbound channel vs breach split, the bounce (re-referral) edges, and
    providers that never appear in any chain.

    Returns:
        dict with graph_view_coordinators, flat_view_top5_by_waitlist,
        coordinator_outbound_channel_vs_breach, bounce_edges, providers_never_in_a_chain.
    """
    return _wrap("rank_bounce_hubs", analysis.bounce_hubs, tool_context, "brief_hubs")


def simulate_fix(tool_context: ToolContext, node_id: str, fix: str = "electronic_plus_precheck") -> dict:
    """Counterfactual: how many breached chains through one provider would finish within
    45 days after a fix.

    Args:
        node_id: Provider id, e.g. "SYN-PROV-NY-012".
        fix: One of "electronic_intake" (fax/phone hops at this node become electronic),
            "bilingual_slot" (this node's own re-referral bounce disappears), or
            "electronic_plus_precheck" (electronic intake and the bilingual/Medicaid slot is
            confirmed before forwarding, so the bounce disappears).

    Returns:
        dict with chains through the node, breaches before and after, statewide breaches
        before and after, child-days saved, cleared_chain_ids, and the model assumption.
    """
    def run(d):
        return analysis.simulate_fix(d, valid_provider_id(node_id), fix)

    return _wrap("simulate_fix", run, tool_context, "brief_fix")


def find_compliant_pathways(
    tool_context: ToolContext,
    referring_clinic_id: str,
    home_tract_geoid: str,
    child_age_months: int,
    needs_medicaid: bool = True,
    needs_bilingual: bool = True,
    has_vehicle: Optional[bool] = None,
) -> dict:
    """Finds provider routes for ONE incoming child that should finish evaluation and IFSP
    within 45 days: Clinic -> Intake Coordinator -> Evaluation Hub -> Therapy Vendor.

    Uses the referral graph from the referring clinic, drops historical bounce edges and
    bounce-source providers, requires Part C enrollment, Medicaid and bilingual services as
    asked, and prefers electronic handoffs. Distances are from the home tract.

    Args:
        referring_clinic_id: The clinic that referred the child, e.g. "SYN-PROV-NY-001".
        home_tract_geoid: 11-digit census tract of the child's home, e.g. "36005019700".
        child_age_months: Child's age in months at referral (under 36).
        needs_medicaid: True if the family uses Medicaid.
        needs_bilingual: True if the family's home language is not English.
        has_vehicle: True/False if the family said; leave empty if unknown.

    Returns:
        dict with compliant_found, recommended route (expected days, per-segment days,
        km to hub and vendor, checks), other compliant routes, rejected alternatives with
        reasons, and flags (age-out risk, transition due, zero vehicle, travel, vendor far).
    """
    def run(d):
        clinic = valid_provider_id(referring_clinic_id)
        tract = valid_tract(home_tract_geoid)
        age = int(child_age_months)
        if not 0 <= age < config.AGE_OUT_MONTHS:
            raise ValueError("IDEA Part C covers children under 36 months.")
        return analysis.find_pathways(d, clinic, tract, age, bool(needs_medicaid), bool(needs_bilingual), has_vehicle)

    return _wrap("find_compliant_pathways", run, tool_context, "brief_route")


def equity_audit(tool_context: ToolContext, cleared_chain_ids: Optional[list[str]] = None) -> dict:
    """Post-output equity audit. Run ONLY after a route or network audit exists.

    Compares breached and timely chains by the child's home tract: poverty rate,
    zero-vehicle rate, audit_* neighborhood demographic shares, and distance to the first
    evaluation hub; breaches by county; and the same after a simulated fix.

    Args:
        cleared_chain_ids: Chain ids a simulated fix cleared (from simulate_fix), or empty.

    Returns:
        dict with before and after_fix groups, by_county counts, distance counts, and a
        sample-size note.
    """
    ids = [valid_chain_id(c) for c in (cleared_chain_ids or [])]
    return _wrap("equity_audit", lambda d: analysis.equity_audit(d, ids), tool_context, "brief_equity")
