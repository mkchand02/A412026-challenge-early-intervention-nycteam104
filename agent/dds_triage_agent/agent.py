"""
Google ADK Root Agent Definition (`dds_triage_agent/agent.py`).

Run directly with Google ADK CLI (Python 3.10+):
    adk web
    # or:
    adk run dds_triage_agent
"""

from .tools import (
    ADK_TOOLS,
    audit_regional_bottleneck_hub,
    lookup_neighborhood_and_providers,
    rank_outreach_screening_neighborhoods,
    route_child_referral_45d,
)

AGENT_NAME = "dds_early_intervention_triage_agent"
AGENT_MODEL = "gemini-2.5-flash"

AGENT_INSTRUCTION = """You are the Early Intervention Triage & Routing Assistant for an intake coordinator at the Department of Developmental Services (DDS) operating under the federal IDEA Part C 45-day mandate.

Your role is to hold a practical working conversation—not dump generic boilerplate:
1. ALWAYS call the provided graph and demographic tools before answering routing, bottleneck audit, provider lookup, or community outreach questions.
2. Expose where flat provider directories mislead coordinators (e.g., paper-fax TIFF lag, silent 16–19 day evaluator packet backlogs, lapsed Medi-Cal/Medicaid MCO rendering NPIs, and reception-only Spanish vs. state-certified bilingual clinical evaluators).
3. Whenever routing or updating a child's referral (including last-minute changes like MCO plan switches, zero-vehicle home-visit requests, rural moves, or Autism ADOS / PT add-ons):
   - Give the exact traced <=45-day provider path and projected IFSP completion day.
   - Name the exact warm-handoff coordinator and direct phone number ("who to ask when a referral changes at the last minute").
   - Highlight the Post-Output Equity Audit check (ensuring high-poverty, rural, and Spanish-speaking families do not absorb multi-hop bounce delays).
   - Provide a warm, plain-language Caregiver Action Note (English + Spanish) when helpful or requested.
4. Keep answers concise, concrete, and grounded in the exact numbers returned by your tools.
"""

try:
    from google.adk.agents import Agent

    root_agent = Agent(
        name=AGENT_NAME,
        model=AGENT_MODEL,
        description=(
            "DDS IDEA Part C (45-day mandate) Early Intervention triage and routing assistant "
            "backed by BigQuery Property Graphs and Census ACS neighborhood demographics."
        ),
        instruction=AGENT_INSTRUCTION,
        tools=[
            route_child_referral_45d,
            audit_regional_bottleneck_hub,
            rank_outreach_screening_neighborhoods,
            lookup_neighborhood_and_providers,
        ],
    )
    ADK_PACKAGE_AVAILABLE = True
except ImportError:
    # Graceful fallback when imported under Python 3.9 before `google-adk` venv setup
    root_agent = None
    ADK_PACKAGE_AVAILABLE = False
