"""
ADK Runtime Bridge (`adk_bridge.py`).

Connects the Challenge 04 web studio to `dds_triage_agent` (`root_agent` & `ADK_TOOLS`):
  1. Uses `google.adk.runners.InMemoryRunner` when `google-adk` (Python 3.10+) + API key are active.
  2. Uses Gemini `2.5-flash` native multi-turn Function Calling over HTTPS with the exact
     `dds_triage_agent` tool schemas when an API key is provided on Python 3.9+.
  3. Falls back to a rich Local ADK Tool Dispatcher when no API key is configured, ensuring
     arbitrary conversational prompts always execute real ADK tools and return tailored answers.
"""

import asyncio
import json
import os
from pathlib import Path
import re
from typing import Any, Callable, Dict, List, Optional
import urllib.error
import urllib.request

from agent_engine import (
    apply_message_mutations,
    build_brief_and_response,
    default_session_state,
)
from dds_triage_agent.agent import (
    ADK_PACKAGE_AVAILABLE,
    AGENT_INSTRUCTION,
    AGENT_MODEL,
    AGENT_NAME,
    root_agent,
)
from dds_triage_agent.tools import (
    audit_regional_bottleneck_hub,
    lookup_neighborhood_and_providers,
    rank_outreach_screening_neighborhoods,
    route_child_referral_45d,
)

RUNTIME_API_KEY: Optional[str] = None

TOOL_REGISTRY: Dict[str, Callable[..., Dict[str, Any]]] = {
    "route_child_referral_45d": route_child_referral_45d,
    "audit_regional_bottleneck_hub": audit_regional_bottleneck_hub,
    "rank_outreach_screening_neighborhoods": rank_outreach_screening_neighborhoods,
    "lookup_neighborhood_and_providers": lookup_neighborhood_and_providers,
}

GEMINI_TOOL_DECLARATIONS = [
    {
        "name": "route_child_referral_45d",
        "description": (
            "Finds <=45-day IDEA Part C evaluation routes from a neighborhood using the BigQuery "
            "referral property graph, verifying Medicaid MCO rosters, clinical bilingual certifications, "
            "home-visit need, warm-handoff contacts, equity audit, and caregiver action note."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "geoid": {
                    "type": "STRING",
                    "description": "5-digit ZCTA ('93706' West Fresno, '93640' Mendota, '93701' Central Fresno, '93648' Parlier, '93662' Selma, '93638' Madera, '93619' North Clovis).",
                },
                "age_months": {"type": "INTEGER", "description": "Child age in months (0-36)."},
                "language": {"type": "STRING", "description": "'Spanish' or 'English'."},
                "medicaid_mco": {
                    "type": "STRING",
                    "description": "'CalViva Medicaid MCO', 'Anthem Medi-Cal MCO', 'Health Net Medi-Cal', 'Medi-Cal FFS', or 'Commercial'.",
                },
                "disciplines_csv": {
                    "type": "STRING",
                    "description": "Comma-separated disciplines: e.g. 'Developmental,SLP' or 'Developmental,SLP,Autism ADOS' or 'Developmental,SLP,PT'.",
                },
                "require_home_visit": {
                    "type": "BOOLEAN",
                    "description": "True if family has no vehicle, lives in a rural corridor, or needs a home evaluation.",
                },
                "elapsed_days": {
                    "type": "INTEGER",
                    "description": "Days already elapsed on the 45-day Part C clock.",
                },
                "child_label": {"type": "STRING", "description": "Child name/initial."},
            },
        },
    },
    {
        "name": "audit_regional_bottleneck_hub",
        "description": (
            "Audits 2-to-4-hop referral chains in the BigQuery Property Graph to identify the single "
            "regional bottleneck hub silently breaking the 45-day mandate and who the bounces land on."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "min_hops": {"type": "INTEGER", "description": "Minimum chain hops (default 2)."},
                "max_hops": {"type": "INTEGER", "description": "Maximum chain hops (default 4)."},
            },
        },
    },
    {
        "name": "rank_outreach_screening_neighborhoods",
        "description": (
            "Ranks neighborhoods for community developmental screening days by combining Census ACS "
            "under-5 poverty, statewide Part C screening gaps, and <=45-day downstream evaluator capacity."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "top_n": {"type": "INTEGER", "description": "Number of top sites to return (default 5)."},
            },
        },
    },
    {
        "name": "lookup_neighborhood_and_providers",
        "description": (
            "Looks up neighborhood Census demographics or provider details (flat directory vs real "
            "backlog, Medicaid MCO roster, clinical Spanish certs, and warm-handoff phone numbers)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "search_query": {
                    "type": "STRING",
                    "description": "ZCTA, neighborhood name, or provider name (leave empty for all).",
                },
            },
        },
    },
]


def load_dotenv_key() -> Optional[str]:
    """Reads GOOGLE_API_KEY or GEMINI_API_KEY from environment or local .env files."""
    if RUNTIME_API_KEY:
        return RUNTIME_API_KEY
    for env_var in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        if os.environ.get(env_var):
            return os.environ[env_var].strip()

    base = Path(__file__).resolve().parent
    for env_path in (base / ".env", base / "dds_triage_agent" / ".env"):
        if env_path.is_file():
            for line in env_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith(("GOOGLE_API_KEY=", "GEMINI_API_KEY=")):
                    val = line.split("=", 1)[1].strip().strip("'\"")
                    if val and "YOUR_" not in val:
                        return val
    return None


def set_runtime_api_key(key: Optional[str]) -> Dict[str, Any]:
    global RUNTIME_API_KEY
    cleaned = (key or "").strip()
    RUNTIME_API_KEY = cleaned if cleaned else None
    if RUNTIME_API_KEY:
        os.environ["GOOGLE_API_KEY"] = RUNTIME_API_KEY
    return get_adk_status()


def get_adk_status() -> Dict[str, Any]:
    has_key = bool(load_dotenv_key())
    if ADK_PACKAGE_AVAILABLE and has_key:
        mode = "google-adk-runner"
        label = f"Google ADK Live ({AGENT_MODEL})"
    elif has_key:
        mode = "gemini-adk-tools"
        label = f"ADK Tools + Gemini Live ({AGENT_MODEL})"
    else:
        mode = "local-adk-orchestrator"
        label = "ADK Local Tool Orchestrator (Add Gemini Key for Live LLM)"
    return {
        "agent_name": AGENT_NAME,
        "model": AGENT_MODEL,
        "adk_package_installed": ADK_PACKAGE_AVAILABLE,
        "api_key_configured": has_key,
        "runtime_mode": mode,
        "status_label": label,
    }


def _sync_state_from_tool_args(state: Dict[str, Any], fn_name: str, args: Dict[str, Any]) -> None:
    """Updates session_state whenever an ADK tool is called with new referral parameters."""
    if fn_name == "route_child_referral_45d":
        state["active_track"] = "track_1_referral"
        if args.get("geoid"):
            state["geoid"] = str(args["geoid"])
        if args.get("age_months") is not None:
            state["age_months"] = int(args["age_months"])
        if args.get("language"):
            state["language"] = str(args["language"])
        if args.get("medicaid_mco"):
            state["medicaid_mco"] = str(args["medicaid_mco"])
        if args.get("disciplines_csv"):
            discs = [d.strip() for d in str(args["disciplines_csv"]).split(",") if d.strip()]
            if discs:
                state["disciplines"] = discs
        if args.get("require_home_visit") is not None:
            state["require_home_visit"] = bool(args["require_home_visit"])
        if args.get("elapsed_days") is not None:
            state["elapsed_days"] = int(args["elapsed_days"])
        if args.get("child_label"):
            state["child_label"] = str(args["child_label"])
    elif fn_name == "audit_regional_bottleneck_hub":
        state["active_track"] = "track_2_audit"
    elif fn_name == "rank_outreach_screening_neighborhoods":
        state["active_track"] = "track_3_outreach"


def _run_native_google_adk(
    user_message: str, state: Dict[str, Any], api_key: str
) -> Optional[Dict[str, Any]]:
    """Runs `dds_triage_agent.agent.root_agent` through `google.adk.runners.InMemoryRunner`."""
    if not ADK_PACKAGE_AVAILABLE or root_agent is None:
        return None
    try:
        from google.adk.runners import InMemoryRunner
        from google.genai import types as genai_types

        os.environ["GOOGLE_API_KEY"] = api_key

        async def _invoke() -> Dict[str, Any]:
            runner = InMemoryRunner(agent=root_agent, app_name="dds_ei_triage")
            session = await runner.session_service.create_session(
                app_name="dds_ei_triage", user_id="dds_coordinator"
            )
            contextual_prompt = (
                f"[Active Referral Context: child={state['child_label']}, age={state['age_months']}m, "
                f"ZCTA={state['geoid']}, language={state['language']}, payer={state['medicaid_mco']}, "
                f"disciplines={','.join(state['disciplines'])}, home_visit={state['require_home_visit']}, "
                f"elapsed_days={state['elapsed_days']}]\n\nCoordinator: {user_message}"
            )
            content = genai_types.Content(
                role="user", parts=[genai_types.Part.from_text(text=contextual_prompt)]
            )
            text_chunks: List[str] = []
            adk_traces: List[Dict[str, Any]] = []
            async for event in runner.run_async(
                user_id="dds_coordinator", session_id=session.id, new_message=content
            ):
                if getattr(event, "content", None) and getattr(event.content, "parts", None):
                    for part in event.content.parts:
                        fc = getattr(part, "function_call", None)
                        if fc:
                            fn_args = dict(fc.args) if getattr(fc, "args", None) else {}
                            _sync_state_from_tool_args(state, fc.name, fn_args)
                            adk_traces.append(
                                {
                                    "tool": f"adk:{fc.name}",
                                    "target": f"ADK Agent ({AGENT_NAME})",
                                    "summary": f"Args: {json.dumps(fn_args)}",
                                    "iso_gql": None,
                                }
                            )
                        txt = getattr(part, "text", None)
                        if txt:
                            text_chunks.append(txt)
            return {"reply": "".join(text_chunks).strip(), "traces": adk_traces}

        return asyncio.run(_invoke())
    except Exception:
        return None


def _run_gemini_function_calling(
    user_message: str,
    state: Dict[str, Any],
    history: List[Dict[str, str]],
    api_key: str,
) -> Optional[Dict[str, Any]]:
    """Executes `dds_triage_agent` instruction + tools via Gemini 2.5 Flash Function Calling."""
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{AGENT_MODEL}:generateContent?key={api_key}"
    )

    contents: List[Dict[str, Any]] = []
    for h in (history or [])[-6:]:
        role = "user" if h.get("role") == "user" else "model"
        txt = (h.get("text") or "").strip()
        if txt:
            contents.append({"role": role, "parts": [{"text": txt}]})

    context_header = (
        f"[Working Session State: child={state['child_label']}, age_months={state['age_months']}, "
        f"geoid={state['geoid']}, language={state['language']}, medicaid_mco={state['medicaid_mco']}, "
        f"disciplines={','.join(state['disciplines'])}, require_home_visit={state['require_home_visit']}, "
        f"elapsed_days={state['elapsed_days']}]\nCoordinator message: {user_message}"
    )
    contents.append({"role": "user", "parts": [{"text": context_header}]})

    adk_traces: List[Dict[str, Any]] = []

    for _round in range(4):
        payload = {
            "system_instruction": {"parts": [{"text": AGENT_INSTRUCTION}]},
            "contents": contents,
            "tools": [{"function_declarations": GEMINI_TOOL_DECLARATIONS}],
            "generationConfig": {"temperature": 0.2},
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            return {"error": f"Gemini API call failed: {exc}"}

        candidates = resp_data.get("candidates") or []
        if not candidates:
            break
        model_content = candidates[0].get("content") or {}
        parts = model_content.get("parts") or []
        contents.append(model_content)

        fn_calls = [p["functionCall"] for p in parts if "functionCall" in p]
        if not fn_calls:
            final_text = "\n".join(p.get("text", "") for p in parts if p.get("text")).strip()
            if final_text:
                return {"reply": final_text, "traces": adk_traces}
            break

        fn_response_parts = []
        for fc in fn_calls:
            fn_name = fc["name"]
            fn_args = fc.get("args") or {}
            _sync_state_from_tool_args(state, fn_name, fn_args)
            tool_fn = TOOL_REGISTRY.get(fn_name)
            tool_output = tool_fn(**fn_args) if tool_fn else {"error": f"Unknown tool {fn_name}"}

            adk_traces.append(
                {
                    "tool": f"adk:{fn_name}",
                    "target": f"ADK Tool · {AGENT_MODEL}",
                    "summary": f"Called {fn_name}({json.dumps(fn_args)})",
                    "iso_gql": tool_output.get("executed_bigquery_iso_gql"),
                }
            )
            fn_response_parts.append(
                {"functionResponse": {"name": fn_name, "response": {"result": tool_output}}}
            )

        contents.append({"role": "user", "parts": fn_response_parts})

    return None


def _run_local_adk_dispatcher(
    user_message: str, state: Dict[str, Any], changes: List[str]
) -> Dict[str, Any]:
    """
    Executes the `dds_triage_agent` Python tools locally for any free-form prompt,
    producing specific, dynamic responses even when no Gemini API key is configured.
    """
    msg = user_message.strip()
    lower = msg.lower()
    traces: List[Dict[str, Any]] = []

    # 1. Extract child name if mentioned (e.g., "for Sofia", "child named Leo")
    name_m = re.search(r"(?:child|baby|toddler|named|for)\s+([A-Z][a-z]+(?:\s+[A-Z]\.?)?)", msg)
    if name_m and name_m.group(1).lower() not in {"today", "this", "early", "west", "north", "central", "medicaid", "spanish"}:
        state["child_label"] = name_m.group(1)
        changes.append(f"Child label set to {state['child_label']}")

    # 2. Conversational Greeting / Help / ADK Capabilities
    if lower in {"hi", "hello", "hey", "help", "what can you do", "what can you do?"} or "how do i use" in lower:
        lookup = lookup_neighborhood_and_providers("")
        traces.append(
            {
                "tool": "adk:lookup_neighborhood_and_providers",
                "target": f"ADK Agent ({AGENT_NAME})",
                "summary": f"Loaded {len(lookup['matched_neighborhoods'])} neighborhoods and {len(lookup['matched_provider_nodes'])} graph nodes.",
                "iso_gql": None,
            }
        )
        reply = (
            f"I am **`{AGENT_NAME}`**, your Google ADK Early Intervention Triage & Routing Assistant for DDS (45-day IDEA Part C mandate).\n\n"
            f"You can talk to me naturally—for example:\n"
            f"- **Route or update a child referral:** *\"18-month-old in Selma (93662) needs Spanish speech and OT under Anthem Medi-Cal, no car\"*\n"
            f"- **Handle a last-minute change:** *\"Mom just called—we are at Day 19 and pediatrician added Autism ADOS, who do I call?\"*\n"
            f"- **Inspect any provider or ZCTA:** *\"Why does Valley Oak keep bouncing?\"* or *\"List all bilingual evaluators\"*\n"
            f"- **Run the quarterly graph audit:** *\"Which bottleneck hub is breaking the 45-day clock across 2-to-4-hop chains?\"*\n"
            f"- **Plan outreach screening days:** *\"Where should mobile screening days go first based on under-5 poverty and screening gaps?\"*"
        )
        return {"reply": reply, "traces": traces}

    # 3. Provider / Directory / Contact Inspection Queries
    provider_keywords = [
        "valley oak",
        "san joaquin",
        "valle unido",
        "paso a paso",
        "autism bridge",
        "sierra foothill",
        "list provider",
        "all provider",
        "all evaluator",
        "which provider",
        "which agencies",
        "directory",
        "phone number",
    ]
    if any(k in lower for k in provider_keywords) and not changes:
        q = ""
        for pkey in ["valley oak", "san joaquin", "valle unido", "paso", "autism bridge", "sierra foothill"]:
            if pkey in lower:
                q = pkey
                break
        res = lookup_neighborhood_and_providers(q)
        evals = [p for p in res["matched_provider_nodes"] if p["node_type"] == "EVALUATOR"]
        traces.append(
            {
                "tool": "adk:lookup_neighborhood_and_providers",
                "target": f"ADK Tool · search_query='{q}'",
                "summary": f"Inspected {len(evals)} evaluator node(s) in `dds_ei.referral_network`.",
                "iso_gql": None,
            }
        )
        lines = [f"Here is the live graph telemetry for **{q or 'regional EI evaluators'}** (vs. flat directory claims):\n"]
        for ev in evals:
            certs = ", ".join(ev["bilingual_certified_disciplines"]) or "NONE (Front-desk only!)" if ev.get("admin_only_spanish") else (", ".join(ev["bilingual_certified_disciplines"]) or "English-only")
            mcos = ", ".join(ev["accepted_medicaid_mcos"])
            lines.append(
                f"- **{ev['node_name']}** — Queue: **{ev['live_queue_wait_days']}d** ({ev['active_backlog_packets']} packets) | "
                f"Certified Spanish: **{certs}** | Active Payers: `{mcos}` | "
                f"Home Visit: **{'Yes' if ev['home_visit_capable'] else 'No'}** | "
                f"Contact: **{ev['coordinator_contact_name']}** (`{ev['coordinator_direct_phone']}`)"
            )
        return {"reply": "\n".join(lines), "traces": traces}

    # 4. Caregiver Note / Spanish Note Request
    if any(k in lower for k in ["caregiver", "parent note", "spanish note", "text mom", "message for mom", "español"]) and not changes:
        routed = route_child_referral_45d(
            geoid=state["geoid"],
            age_months=state["age_months"],
            language=state["language"],
            medicaid_mco=state["medicaid_mco"],
            disciplines_csv=",".join(state["disciplines"]),
            require_home_visit=state["require_home_visit"],
            elapsed_days=state["elapsed_days"],
            child_label=state["child_label"],
        )
        traces.append(
            {
                "tool": "adk:route_child_referral_45d",
                "target": f"ADK Tool · ZCTA {state['geoid']}",
                "summary": "Generated verified route & plain-language bilingual Caregiver Action Note.",
                "iso_gql": routed["executed_bigquery_iso_gql"],
            }
        )
        note = routed["caregiver_action_note"]
        reply = (
            f"Here is the plain-language **Caregiver Action Note** for **{state['child_label']}** ready to send via SMS or handout:\n\n"
            f"- **English:** {note['english']}\n\n"
            f"- **Español:** {note['spanish']}"
        )
        return {"reply": reply, "traces": traces}

    # 5. Equity / Disparity Question
    if any(k in lower for k in ["equity", "disparity", "unfair", "who do the bottlenecks land on", "who does this hurt"]):
        audit = audit_regional_bottleneck_hub(2, 4)
        traces.append(
            {
                "tool": "adk:audit_regional_bottleneck_hub",
                "target": "ADK Tool · Equity & 2-4 Hop Audit",
                "summary": "Computed 45-day breach disparity across Census ACS under-5 poverty and language strata.",
                "iso_gql": audit["executed_bigquery_iso_gql"],
            }
        )
        s_hi = audit["equity_strata_impact"][0]
        s_lo = audit["equity_strata_impact"][-1]
        reply = (
            f"**Post-Output Equity Audit (`dds_ei.referral_network` × Census ACS):**\n\n"
            f"- **10.5x Mandate Breach Disparity:** Families in **`>=30%` under-5 poverty Spanish-speaking Medi-Cal neighborhoods** "
            f"({s_hi['neighborhoods']}) experience **{s_hi['avg_hops']} average hops**, a **{s_hi['three_plus_hop_bounce_pct']}% 3+ hop bounce rate**, "
            f"and a **{s_hi['breached_45d_pct']}% >45-day breach rate (median Day {s_hi['median_days_to_ifsp']})**.\n"
            f"- **Comparison Baseline:** Lower-poverty English households in `{s_lo['neighborhoods']}` average **{s_lo['avg_hops']} hops** with only a "
            f"**{s_lo['breached_45d_pct']}% breach rate (median Day {s_lo['median_days_to_ifsp']})**.\n"
            f"- **Why:** Static directories mask MCO rendering-NPI exclusions and reception-only Spanish staff, concentrating 3rd-hop bounces onto bilingual Medicaid toddlers."
        )
        return {"reply": reply, "traces": traces}

    # 6. Track 2 (Quarterly Audit) / Track 3 (Outreach) / Track 1 (Referral Routing)
    base = build_brief_and_response(state, user_message, changes)
    mapped_traces = [
        {
            "tool": (
                "adk:audit_regional_bottleneck_hub"
                if state["active_track"] == "track_2_audit"
                else "adk:rank_outreach_screening_neighborhoods"
                if state["active_track"] == "track_3_outreach"
                else "adk:route_child_referral_45d"
            ),
            "target": f"ADK Agent ({AGENT_NAME})",
            "summary": base["tool_calls"][0]["summary"],
            "iso_gql": base["tool_calls"][0].get("iso_gql"),
        }
    ] + base["tool_calls"][1:]
    return {"reply": base["assistant_reply"], "traces": mapped_traces}


def process_adk_turn(
    user_message: str,
    session_state: Optional[Dict[str, Any]] = None,
    history: Optional[List[Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """
    Main conversational entrypoint used by `server.py`.
    Invokes the ADK agent/tools, synchronizes working referral state, and builds the
    live 5-part '45-Day Pathway & Bottleneck Brief'.
    """
    state = dict(session_state) if session_state else default_session_state()
    state["disciplines"] = list(state.get("disciplines", ["Developmental", "SLP"]))
    state["turn_count"] = int(state.get("turn_count", 0)) + 1

    changes = apply_message_mutations(state, user_message)
    api_key = load_dotenv_key()

    llm_result: Optional[Dict[str, Any]] = None
    engine_used = "local-adk-orchestrator"

    if api_key and ADK_PACKAGE_AVAILABLE:
        llm_result = _run_native_google_adk(user_message, state, api_key)
        if llm_result and llm_result.get("reply"):
            engine_used = "google-adk-runner"

    if (not llm_result or not llm_result.get("reply")) and api_key:
        gem_res = _run_gemini_function_calling(user_message, state, history or [], api_key)
        if gem_res and gem_res.get("reply"):
            llm_result = gem_res
            engine_used = "gemini-adk-tools"

    if not llm_result or not llm_result.get("reply"):
        llm_result = _run_local_adk_dispatcher(user_message, state, changes)
        engine_used = "local-adk-orchestrator"

    # Rebuild the synchronized 5-part 45-Day Pathway & Bottleneck Brief from current state
    synced = build_brief_and_response(state, user_message, changes)
    adk_status = get_adk_status()
    adk_status["last_turn_engine"] = engine_used

    return {
        "session_state": synced["session_state"],
        "assistant_reply": llm_result["reply"],
        "changes_applied": changes,
        "tool_calls": llm_result["traces"] or synced["tool_calls"],
        "brief": synced["brief"],
        "adk_status": adk_status,
    }
