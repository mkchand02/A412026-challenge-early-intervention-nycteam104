"""Guardrails enforced in code, not just in prompts (Rigor: "keep audit_* out of routing").

* block_audit_and_writes: on network_auditor. MCP SQL may only read an allowlist of tables
  (provider directory, referral logs, agency performance, the graph). The ACS tract table,
  which holds audit_*, is never reachable through MCP, so SELECT * cannot leak it either.
  Anything that is not a read-only SELECT / WITH / GRAPH statement is refused.
* guard_router_request: on the root agent. Refuses a pathway_router request that carries
  audit_* fields or race/ethnicity terms.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from google.adk.tools import BaseTool, ToolContext

_RACE_TERMS = re.compile(
    r"\b(audit_\w*|race|racial|ethnicity|ethnic|hispanic|latino|latina|latinx|black|white|asian|indigenous|native american)\b",
    re.IGNORECASE,
)
_WRITE_SQL = re.compile(r"\b(insert|update|delete|merge|create|drop|alter|truncate|grant|revoke)\b", re.IGNORECASE)
_READ_START = re.compile(r"^\s*(\(|select|with|graph)\b", re.IGNORECASE)


MCP_ALLOWED_TABLES = {
    "pediatric_and_ei_provider_directory",
    "deidentified_part_c_referral_logs",
    "idea_part_c_agency_performance",
    "referralgraph",
}
_KNOWN_TABLES = MCP_ALLOWED_TABLES | {
    "acs_under5_tract_demographics",
    "nsch_developmental_screening_survey",
}
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# Names of our own function tools; everything else on the auditor is an MCP tool.
OWN_TOOLS = {
    "validate_data_traps", "trace_breached_chains", "trace_chain_path",
    "rank_bounce_hubs", "simulate_fix", "find_compliant_pathways", "equity_audit",
}


def block_audit_and_writes(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Optional[dict]:
    if getattr(tool, "name", "") in OWN_TOOLS:
        return None  # our own function tools are already safe
    text = " ".join(str(v) for v in args.values())
    lowered = text.lower()
    if "audit_" in lowered:
        return {"error": "Blocked: audit_* columns are reserved for the post-output equity audit."}
    used = {t.lower() for t in _IDENT.findall(text)} & {t for t in _KNOWN_TABLES}
    blocked = used - MCP_ALLOWED_TABLES
    if blocked:
        return {"error": f"Blocked: MCP may not read {sorted(blocked)}. Allowed: {sorted(MCP_ALLOWED_TABLES)}."}
    sql = str(args.get("query") or args.get("sql") or "")
    if sql and (not _READ_START.match(sql) or _WRITE_SQL.search(sql)):
        return {"error": "Blocked: only read-only SELECT / WITH / GRAPH queries are allowed."}
    return None


def guard_router_request(tool: BaseTool, args: dict[str, Any], tool_context: ToolContext) -> Optional[dict]:
    if getattr(tool, "name", "") != "pathway_router":
        return None
    text = " ".join(str(v) for v in args.values())
    if _RACE_TERMS.search(text):
        return {
            "error": (
                "Blocked: routing requests may not include race, ethnicity or audit_* data. "
                "Send only clinic id, home tract, age, Medicaid, home language, concern and vehicle."
            )
        }
    return None

