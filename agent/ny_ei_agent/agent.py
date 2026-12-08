"""NY IDEA Part C triage agent: 1 root agent + 4 specialists (ADK AgentTool).

Run locally:   cd agent && adk web          (pick "ny_ei_agent")
Deploy:        see agent/ny_ei_agent/README.md

Why AgentTool instead of sub_agents: the root must gather a route, a diagnosis, an audit and a
note in ONE turn to write the Brief. Each specialist runs with only what the root sends it, so the
router never sees equity output (notebook Section 11: audit_* banned from triage prompts).
"""

from google.adk.agents import LlmAgent
from google.adk.tools.agent_tool import AgentTool

from . import config, prompts
from .guards import block_audit_and_writes, guard_router_request
from .mcp import bigquery_mcp_toolset
from .tools import (
    equity_audit,
    find_compliant_pathways,
    rank_bounce_hubs,
    simulate_fix,
    trace_breached_chains,
    trace_chain_path,
    validate_data_traps,
)

pathway_router = LlmAgent(
    name="pathway_router",
    model=config.MODEL,
    description="Finds a <=45-day Clinic -> Coordinator -> Eval Hub -> Therapy route for ONE incoming child.",
    instruction=prompts.ROUTER,
    tools=[find_compliant_pathways],  # no SQL, no MCP: cannot reach audit_* by construction
)

_auditor_tools = [trace_breached_chains, trace_chain_path, rank_bounce_hubs, simulate_fix]
_mcp = bigquery_mcp_toolset()
if _mcp is not None:
    _auditor_tools.append(_mcp)

network_auditor = LlmAgent(
    name="network_auditor",
    model=config.MODEL,
    description="Traces breached multi-hop chains, finds bounce hubs (flat vs graph view) and simulates one fix.",
    instruction=prompts.AUDITOR,
    tools=_auditor_tools,
    before_tool_callback=block_audit_and_writes,
)

equity_auditor = LlmAgent(
    name="equity_auditor",
    model=config.MODEL,
    description="Post-output equity audit of breached vs timely chains by home tract. Run only after a route or audit.",
    instruction=prompts.EQUITY,
    tools=[equity_audit],  # the only agent whose tool reads audit_* columns
)

family_communicator = LlmAgent(
    name="family_communicator",
    model=config.MODEL,
    description="Writes a plain-language caregiver action note in English and Spanish from the steps it is given.",
    instruction=prompts.FAMILY,
    tools=[],  # no data access
)

root_agent = LlmAgent(
    name="intake_coordinator",
    model=config.MODEL,
    description="NY IDEA Part C intake and quality assistant that assembles the 45-Day Pathway & Bottleneck Brief.",
    instruction=prompts.ROOT,
    tools=[
        validate_data_traps,
        AgentTool(agent=pathway_router),
        AgentTool(agent=network_auditor),
        AgentTool(agent=equity_auditor),
        AgentTool(agent=family_communicator),
    ],
    before_tool_callback=guard_router_request,
)
