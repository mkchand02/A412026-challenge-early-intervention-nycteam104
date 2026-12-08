"""The five specialist agents.

Tool ownership is the bias guardrail: pathway_router holds no tool that can return
audit_* columns and no ad-hoc SQL tool; only equity_auditor holds equity_audit.
"""

from __future__ import annotations

import re

from google.adk.agents import LlmAgent
from google.genai import types

from . import config, prompts, tools
from .mcp import bigquery_mcp_toolset, readonly_no_audit_guard, readonly_sql_guard

_ROUTE_LINE = re.compile(r"RECOMMENDED_ROUTE:\s*(.*)", re.I)
_PID = re.compile(r"SYN-PROV-[A-Z]{2}-\d{3}")


def verify_recommended_route(callback_context) -> types.Content | None:
    """after_agent_callback on pathway_router.

    The recommended route in the router's answer must be one the routing tool
    verified (<=45 days, Medicaid / Part C / bilingual checks passed). Otherwise the
    answer is replaced: with the top verified route, or with an honest escalation.
    """
    state = callback_context.state
    text = str(state.get("recommended_route", "") or "")
    verified = [list(r) for r in (state.get("verified_routes") or [])]
    summaries = state.get("verified_route_summaries") or []
    escalation = state.get("route_escalation")

    m = None
    for m in _ROUTE_LINE.finditer(text):
        pass  # keep the last RECOMMENDED_ROUTE line
    proposed = _PID.findall(m.group(1)) if m else []

    if proposed and proposed in verified:
        return None
    if not proposed and not verified:
        return None  # router correctly reported no route (or the tool was not reached)

    if verified:
        msg = (
            "[Guardrail] The draft recommendation did not match a route verified by the graph routing tool, "
            "so it was replaced.\nVerified <=45-day route: " + summaries[0]
            + ("\nAlternatives: " + "; ".join(summaries[1:]) if len(summaries) > 1 else "")
            + "\nRECOMMENDED_ROUTE: " + " -> ".join(verified[0])
        )
    else:
        options = "; ".join((escalation or {}).get("options", [])) or "escalate to the regional Part C lead agency"
        msg = (
            "[Guardrail] No route verified by the graph routing tool clears 45 days with the required Medicaid, "
            f"Part C and language match. Escalation: {options}.\nRECOMMENDED_ROUTE: NONE"
        )
    state["recommended_route"] = msg
    return types.Content(role="model", parts=[types.Part.from_text(text=msg)])


# Part C evaluation, the IFSP and service coordination are free to every family. The Coca test run
# produced "sliding scale" wording, so any fee sentence in the family note is replaced in code.
_FEE_SENTENCE = re.compile(
    r"[^.!?\n]*\b(sliding[- ]scale|sliding[- ]fee|co-?pays?|copagos?|escala (m[oó]vil|variable|de pagos?)|"
    r"tarifa (m[oó]vil|variable))\b[^.!?\n]*[.!?]?",
    re.I,
)
_FREE_EN = "Evaluation, the family plan and service coordination are free for your family."
_FREE_ES = "La evaluación, el plan familiar y la coordinación de servicios son gratuitos para su familia."


def scrub_fee_language(text: str) -> str:
    def repl(m: re.Match) -> str:
        s = m.group(0)
        spanish = bool(re.search(r"[áéíóúñ¿¡]|\b(la|el|su|para|familia|servicios|pueden?)\b", s, re.I))
        lead = s[: len(s) - len(s.lstrip())]
        return lead + (_FREE_ES if spanish else _FREE_EN)

    return _FEE_SENTENCE.sub(repl, text or "")


def fix_fee_language(callback_context, llm_response):
    """after_model_callback on family_comms."""
    content = getattr(llm_response, "content", None)
    if not content or not content.parts:
        return None
    changed = False
    for part in content.parts:
        if part.text:
            new = scrub_fee_language(part.text)
            if new != part.text:
                part.text, changed = new, True
    return llm_response if changed else None


def _mcp() -> list:
    ts = bigquery_mcp_toolset()
    return [ts] if ts else []


def build_intake_agent() -> LlmAgent:
    return LlmAgent(
        name="intake_agent",
        model=config.MODEL,
        description="Validates a new Part C referral packet (tract, age/aging-out, language, Medicaid) and tract context.",
        instruction=prompts.INTAKE,
        tools=[tools.resolve_home_tract, tools.check_referral_packet, tools.get_tract_context],
        output_key="intake_summary",
    )


def build_pathway_router() -> LlmAgent:
    return LlmAgent(
        name="pathway_router",
        model=config.MODEL,
        description="Finds a verified <=45-day Clinic -> Coordinator -> Eval Hub -> Vendor route for one child.",
        instruction=prompts.ROUTER,
        tools=[tools.find_compliant_pathways, tools.render_pathway_diagram, tools.get_tract_context],
        output_key="recommended_route",
        after_agent_callback=verify_recommended_route,
    )


def build_network_auditor() -> LlmAgent:
    return LlmAgent(
        name="network_auditor",
        model=config.MODEL,
        description="Traces breached multi-hop referral chains, ranks bounce hubs, simulates one network fix.",
        instruction=prompts.AUDITOR,
        tools=[tools.trace_breached_chains, tools.find_bounce_hubs, tools.simulate_hub_fix,
               tools.render_pathway_diagram, *_mcp()],
        before_tool_callback=readonly_no_audit_guard,
        output_key="bounce_hub_finding",
    )


def build_equity_auditor() -> LlmAgent:
    return LlmAgent(
        name="equity_auditor",
        model=config.MODEL,
        description="Post-output Equity Audit of 45-day breaches by tract poverty, zero-vehicle and audit_* shares.",
        instruction=prompts.EQUITY,
        tools=[tools.equity_audit, *_mcp()],
        before_tool_callback=readonly_sql_guard,
        output_key="equity_finding",
    )


def build_family_comms() -> LlmAgent:
    return LlmAgent(
        name="family_comms",
        model=config.MODEL,
        description="Writes a plain-language English + Spanish caregiver action note from the recommended route.",
        instruction=prompts.COMMS,
        output_key="caregiver_note",
        after_model_callback=fix_fee_language,
    )
