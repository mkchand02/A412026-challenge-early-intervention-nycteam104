"""First Milestones: IDEA Part C triage and network-audit agent (ADK entry point).

`root_agent` is what `adk web`, `adk run` and `adk deploy` load.

The root orchestrator calls each specialist through AgentTool, so it keeps control
of the conversation and assembles the 45-Day Pathway & Bottleneck Brief itself.
(An ADK agent can only have one parent, so the specialists are not also wired as
transfer targets.)
"""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.tools.agent_tool import AgentTool

from . import config, prompts
from .subagents import (
    build_equity_auditor,
    build_family_comms,
    build_intake_agent,
    build_network_auditor,
    build_pathway_router,
)

root_agent = LlmAgent(
    name="first_milestones",
    model=config.MODEL,
    description="IDEA Part C triage and network-audit assistant: <=45-day routing, bounce hubs, equity audit.",
    instruction=prompts.root_instruction(config.GEOCODING_ENABLED),
    tools=[
        AgentTool(agent=build_intake_agent()),
        AgentTool(agent=build_pathway_router()),
        AgentTool(agent=build_network_auditor()),
        AgentTool(agent=build_equity_auditor()),
        AgentTool(agent=build_family_comms()),
    ],
)
