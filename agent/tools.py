"""ADK function tools. Thin wrappers over routing.py that return JSON-safe dicts.

Tool -> agent ownership (see subagents.py) is what keeps audit_* data out of routing:
only equity_audit reads those columns, and only equity_auditor holds it.
"""

from __future__ import annotations

import json
import math

from google.adk.tools import ToolContext

from . import queries, routing
from .backend import get_backend


def _safe(obj):
    """Convert numpy / pandas scalars and NaN into plain JSON types."""
    return json.loads(json.dumps(obj, default=_default))


def _default(o):
    if hasattr(o, "item"):
        v = o.item()
        return None if isinstance(v, float) and math.isnan(v) else v
    if hasattr(o, "isoformat"):
        return o.isoformat()
    return str(o)


def _err(e: Exception) -> dict:
    return {"error": f"{type(e).__name__}: {e}", "hint": "Report the failure honestly; do not invent results."}


# --------------------------------------------------------------------------- intake
def check_referral_packet(
    home_tract_geoid: str,
    child_age_months: int,
    home_language: str,
    has_medicaid: bool,
    concern_domain: str,
    referring_clinic_id: str = "",
    family_has_vehicle: str = "unknown",
    child_name: str = "",
    symptoms: str = "",
    tool_context: ToolContext | None = None,
) -> dict:
    """Validate an incoming Part C referral packet before it is routed.

    Checks the 11-character census tract GEOID, Part C age eligibility (under 36
    months) and aging-out urgency (33+ months), missing fields, and whether the
    referring clinic can serve the family's language. Saves the child profile to
    session state as `child_profile`.

    Args:
      home_tract_geoid: 11-digit census tract GEOID of the child's home, as a string.
      child_age_months: Child's age in months.
      home_language: Primary language spoken at home, e.g. "Spanish" or "English".
      has_medicaid: True if the child is covered by Medicaid.
      concern_domain: One of "Expressive Speech/Language", "Social-Communication / Autism Screen",
        "Motor Milestone Delay", "Feeding & Sensory".
      referring_clinic_id: Optional SYN-PROV-* id of the screening clinic that sent the referral.
      family_has_vehicle: "yes", "no" or "unknown".
      child_name: The child's first name or nickname, if the coordinator gave one.
      symptoms: What the family or clinic noticed, in plain words (used to check the concern area).

    Also flags a concern area that does not match the symptoms, and picks the nearest clinic
    (and says so) when no referring clinic is given.
    """
    try:
        out = routing.check_referral_packet(
            get_backend(), home_tract_geoid, child_age_months, home_language, has_medicaid,
            concern_domain, referring_clinic_id, family_has_vehicle, child_name, symptoms,
        )
        if tool_context is not None:
            tool_context.state["child_profile"] = _safe(out["child_profile"])
        return _safe(out)
    except Exception as e:  # noqa: BLE001
        return _err(e)


def get_tract_context(home_tract_geoid: str) -> dict:
    """Neighbourhood context for a census tract (real ACS data, routing-safe columns only).

    Returns under-5 population, poverty and zero-vehicle household rates, whether the
    transport guardrail is active, the regional Part C agency and its 45-day IFSP rate,
    and the nearest screening clinics and evaluation hubs by distance.

    Args:
      home_tract_geoid: 11-digit census tract GEOID as a string (keep leading zeros).
    """
    try:
        return _safe(routing.tract_context(get_backend(), home_tract_geoid))
    except Exception as e:  # noqa: BLE001
        return _err(e)


def resolve_home_tract(address: str) -> dict:
    """Turn a family's home address or a place name into an 11-digit census tract GEOID.

    Uses Google Maps Geocoding (if GOOGLE_MAPS_API_KEY is set) and a point-in-tract
    lookup against the loaded ACS tract boundaries; falls back to the US Census
    Geocoder (street addresses only). If the address is outside the loaded tracts it
    says so and suggests the nearest loaded tract, which must be confirmed before
    routing. The address itself is not stored or returned.

    Args:
      address: Street address with city/ZIP, or a place name, e.g. "1 E 161st St, Bronx, NY 10451".
    """
    try:
        from .geocode import resolve

        return _safe(resolve(get_backend(), address))
    except Exception as e:  # noqa: BLE001
        return _err(e)


# --------------------------------------------------------------------------- routing
def find_compliant_pathways(
    home_tract_geoid: str,
    needs_medicaid: bool,
    home_language: str,
    referring_clinic_id: str = "",
    require_evaluation: bool = True,
    family_has_vehicle: str = "unknown",
    child_age_months: int = 0,
    tool_context: ToolContext | None = None,
) -> dict:
    """Find Clinic -> Intake Coordinator -> Eval Hub -> Therapy Vendor routes that clear 45 days.

    Runs a variable-length ISO GQL traversal over the ReferralGraph, estimates the
    cumulative days from observed handoff waits, and REJECTS in code any route that
    exceeds 45 days, lacks Medicaid acceptance (if needed), lacks Part C vendor
    enrollment, or lacks bilingual services (if the home language is not English).
    Ranks compliant routes by transport barrier, then days, then eval-hub distance.
    Returns the recommendation, alternatives, rejected-route reasons and an
    escalation plan when no compliant or reachable route exists.

    Args:
      home_tract_geoid: 11-digit census tract GEOID of the child's home.
      needs_medicaid: True if every provider on the route must accept Medicaid.
      home_language: Family's primary home language, e.g. "Spanish".
      referring_clinic_id: SYN-PROV-* id of the referring clinic; empty = the nearest clinic to the
        tract is used and flagged (inputs.clinic_auto_selected, warnings).
      require_evaluation: Keep True so routes include a multidisciplinary evaluation hub.
      family_has_vehicle: "yes", "no" or "unknown" (unknown uses the tract zero-vehicle rate).
      child_age_months: Optional age, used to project age at route completion.
    """
    if tool_context is not None:  # a failed call must not leave an earlier child's routes "verified"
        tool_context.state["verified_routes"] = []
        tool_context.state["verified_route_summaries"] = []
        tool_context.state["route_escalation"] = None
    try:
        out = routing.find_compliant_pathways(
            get_backend(), home_tract_geoid, needs_medicaid, home_language, referring_clinic_id,
            require_evaluation, family_has_vehicle, child_age_months,
        )
        out = _safe(out)
        if "error" not in out:
            out["graph_query"] = queries.candidate_paths_gql(3)
        if tool_context is not None and "error" not in out:
            verified = [r for r in [out.get("recommended")] + out.get("alternatives", []) if r]
            tool_context.state["verified_routes"] = [r["node_ids"] for r in verified]
            tool_context.state["verified_route_summaries"] = [
                f"{r['route']} (~{r['est_total_days']} days, eval hub {r['eval_hub_km']} km)" for r in verified
            ]
            tool_context.state["route_escalation"] = out.get("escalation")
        return out
    except Exception as e:  # noqa: BLE001
        return _err(e)


def render_pathway_diagram(node_ids: str = "", case_chain_id: str = "") -> dict:
    """Draw a route or a historical referral chain as a hop table plus a Mermaid diagram.

    Show hop_table_markdown to the coordinator: the ADK dev UI does not draw Mermaid.

    Pass either `node_ids` (provider ids separated by "->" or commas) for a proposed
    route, or `case_chain_id` (e.g. "CHAIN-NY-040") for a historical episode. Edges
    show channel, days and the running total against the 45-day clock.

    Args:
      node_ids: e.g. "SYN-PROV-NY-001 -> SYN-PROV-NY-009 -> SYN-PROV-NY-017 -> SYN-PROV-NY-028".
      case_chain_id: Historical chain id to draw instead of a proposed route.
    """
    try:
        b = get_backend()
        if case_chain_id:
            cid = case_chain_id.strip()
            m = routing.mermaid_for_chain(b, cid)
            if not m:
                return {"error": f"Unknown case_chain_id {case_chain_id}"}
            table, total = routing.hop_table_for_chain(b, cid)
            return {"hop_table_markdown": table, "total_days": total,
                    "verdict": f"{total} days: {'within' if total <= 45 else 'OVER'} the 45-day limit", "mermaid": m}
        ids = routing.PROVIDER_RE.findall(node_ids or "")
        if len(ids) < 2:
            return {"error": "Provide at least two SYN-PROV-* ids or a case_chain_id."}
        table, total = routing.hop_table_for_nodes(b, ids)
        return {"hop_table_markdown": table, "total_days": total,
                "verdict": f"about {total} days (historical averages, not a promise)", "mermaid": routing.mermaid_for_nodes(b, ids)}
    except Exception as e:  # noqa: BLE001
        return _err(e)


# --------------------------------------------------------------------------- network audit
def trace_breached_chains(min_hops: int = 3, max_hops: int = 4, top_n: int = 8) -> dict:
    """Trace historical referral chains that breached the 45-day IDEA Part C clock.

    Executes an ISO GQL variable-length traversal (-[ReferralHandoff]->{2,4}) with
    case_chain_id correlated across every hop, then returns breach counts, breaches
    per intake coordinator, and the longest breached chains hop by hop.

    Args:
      min_hops: Minimum chain length to report (2-4).
      max_hops: Maximum chain length to report (2-4).
      top_n: How many of the longest breached chains to list in detail.
    """
    try:
        min_hops, max_hops = max(2, int(min_hops)), min(4, int(max_hops))
        out = _safe(routing.trace_breached_chains(get_backend(), min_hops, max_hops, int(top_n)))
        out["graph_query"] = queries.traced_chains_gql(2, 4)
        return out
    except Exception as e:  # noqa: BLE001
        return _err(e)


def find_bounce_hubs(top_n: int = 5) -> dict:
    """Rank the intermediary CareNodes that sit on breached multi-hop chains.

    Compares each node's graph footprint (breached chains, child-days over 45,
    re-referral bounces, outgoing paper-fax share) with its flat-table metrics
    (internal wait, waitlist rank), and shows what a naive waitlist sort points at.

    Args:
      top_n: Number of nodes to return per ranking.
    """
    try:
        return _safe(routing.bounce_hubs(get_backend(), int(top_n)))
    except Exception as e:  # noqa: BLE001
        return _err(e)


def simulate_hub_fix(provider_id: str = "", fix: str = "auto", top_n: int = 5) -> dict:
    """Counterfactual: how many breaches and delayed child-days one network fix would remove.

    Fixes: "e_referral" (replace a node's paper-fax handoffs with e-referral),
    "e_referral_bilingual_precheck" (coordinator e-refers straight to a hub with an
    open bilingual slot, removing the evaluator bounce), "bilingual_eval_slot"
    (fund a bilingual evaluator at an eval hub), "medicaid_credential_fix" (therapy
    vendor fixes its Medicaid credential hold). Leave provider_id empty to rank every
    node and fix and return the single best investment.

    Args:
      provider_id: SYN-PROV-* id to test, or empty to rank all candidates.
      fix: One of the fixes above, or "auto" for every fix that applies to the node's role.
      top_n: Number of ranked options to return when provider_id is empty.
    """
    try:
        return _safe(routing.simulate_hub_fix(get_backend(), provider_id.strip(), fix, int(top_n)))
    except Exception as e:  # noqa: BLE001
        return _err(e)


# --------------------------------------------------------------------------- equity (post-output)
def equity_audit(fix_provider_id: str = "", fix: str = "") -> dict:
    """POST-OUTPUT Equity Audit of 45-day breaches by neighbourhood.

    Joins every graph-traced chain's child_home_tract_geoid to real ACS tract data
    (poverty, zero-vehicle households, audit_* demographic shares) and compares
    breached with timely episodes, by county and by median splits. Optionally shows
    how a network fix changes the breach rates. Never use its output for routing.

    Args:
      fix_provider_id: Optional SYN-PROV-* id of a node to fix in the comparison.
      fix: Optional fix name (see simulate_hub_fix); defaults to the best fix for the node's role.
    """
    try:
        return _safe(routing.equity_audit(get_backend(), fix_provider_id.strip(), fix.strip()))
    except Exception as e:  # noqa: BLE001
        return _err(e)
