"""FastAPI server for the First Milestones web UI.

Serves:
  - Main chat interface (`/`) with the Recommended Pathway appended directly to the page.
  - Streaming ADK chat endpoint (`/api/chat/stream`) & JSON endpoint (`/api/chat`)
    backed directly by `agent.agent.root_agent`.
  - Instant sample pathway preview (`/api/demo/pathway`) backed by `agent.routing`
    (real parquet / BigQuery backend, zero LLM latency) for quick UI exploration.

Run from repo root:
    .venv312/bin/uvicorn web.server:app --reload --port 8080
"""

from __future__ import annotations

import asyncio
import datetime
import json
import logging
import math
import re
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types as genai_types
from pydantic import BaseModel, Field

from agent import config as agent_config
from agent import routing
from agent.agent import root_agent
from agent.backend import get_backend

logger = logging.getLogger("first_milestones.web")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

WEB_DIR = Path(__file__).resolve().parent
STATIC_DIR = WEB_DIR / "static"

APP_NAME = "first_milestones"
USER_ID = "part_c_coordinator"
MAX_STORED_PATHWAYS = 200

SPECIALIST_META: dict[str, dict[str, str]] = {
    "intake_agent": {
        "label": "Intake Check",
        "verb": "Validating child profile & neighborhood context",
    },
    "pathway_router": {
        "label": "Care Path",
        "verb": "Finding verified care paths within 45 days",
    },
    "network_auditor": {
        "label": "Network Audit",
        "verb": "Checking referral bottlenecks & improvement options",
    },
    "equity_auditor": {
        "label": "Equity Audit",
        "verb": "Running post-output Equity Audit",
    },
    "family_comms": {
        "label": "Caregiver Note",
        "verb": "Drafting English & Spanish caregiver note",
    },
}

_SESSION_SERVICE = InMemorySessionService()
_SESSION_LOCKS: dict[str, asyncio.Lock] = {}
_CREATED_SESSIONS: set[str] = set()
_PATHWAYS: OrderedDict[str, dict[str, Any]] = OrderedDict()
_SESSION_PATHWAYS: dict[str, list[str]] = {}


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=6000)
    session_id: str = Field(default="default", max_length=128)


class DemoPathwayRequest(BaseModel):
    scenario: str = Field(default="bronx_speech", max_length=64)
    session_id: str = Field(default="default", max_length=128)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _safe_json(value: Any) -> Any:
    """Convert numpy/pandas/datetime/NaN values into strict JSON-compatible types."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        return None if (math.isnan(value) or math.isinf(value)) else value
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _safe_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe_json(v) for v in value]
    if hasattr(value, "item") and callable(value.item):
        try:
            return _safe_json(value.item())
        except Exception:
            pass
    if hasattr(value, "model_dump") and callable(value.model_dump):
        try:
            return _safe_json(value.model_dump())
        except Exception:
            pass
    return str(value)


def _clean_session_id(session_id: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]", "_", (session_id or "default").strip())[:64]
    return cleaned or "default"


def _session_lock(session_id: str) -> asyncio.Lock:
    if session_id not in _SESSION_LOCKS:
        _SESSION_LOCKS[session_id] = asyncio.Lock()
    return _SESSION_LOCKS[session_id]


async def _ensure_session(session_id: str) -> None:
    if session_id not in _CREATED_SESSIONS:
        existing = await _SESSION_SERVICE.get_session(
            app_name=APP_NAME,
            user_id=USER_ID,
            session_id=session_id,
        )
        if existing is None:
            await _SESSION_SERVICE.create_session(
                app_name=APP_NAME,
                user_id=USER_ID,
                session_id=session_id,
            )
        _CREATED_SESSIONS.add(session_id)


def _enrich_route(route: dict[str, Any] | None) -> dict[str, Any] | None:
    """Attach full provider directory node metadata and a Mermaid diagram to a route."""
    if not route or not isinstance(route, dict):
        return None
    b = get_backend()
    prov = b.provider_index()
    enriched = dict(route)
    node_ids: list[str] = list(route.get("node_ids") or [])

    role_km = {
        "Screening_Pediatric_Clinic": route.get("clinic_km"),
        "Multidisciplinary_Eval_Hub": route.get("eval_hub_km"),
        "EI_Therapy_Vendor": route.get("therapy_vendor_km"),
    }

    nodes: list[dict[str, Any]] = []
    for idx, pid in enumerate(node_ids):
        if pid in prov.index:
            p = prov.loc[pid]
            role = str(p["node_role"])
            nodes.append(
                {
                    "step": idx + 1,
                    "provider_id": pid,
                    "name": str(p["synthetic_organization_name"]),
                    "role": role,
                    "role_label": role.replace("_", " "),
                    "accepts_medicaid": bool(p["accepts_medicaid"]),
                    "bilingual_services_listed": bool(p["bilingual_services_listed"]),
                    "part_c_vendor_enrolled": bool(p["part_c_vendor_enrolled"]),
                    "median_internal_wait_days": int(p["median_internal_wait_days"]),
                    "active_waitlist_count": int(p["active_waitlist_count"]),
                    "km": role_km.get(role),
                }
            )
        else:
            nodes.append(
                {
                    "step": idx + 1,
                    "provider_id": pid,
                    "name": pid,
                    "role": "Unknown",
                    "role_label": "Provider",
                    "km": None,
                }
            )

    # Ensure each hop also carries from_name for readable hop tables.
    name_map = {n["provider_id"]: n["name"] for n in nodes}
    hops = []
    for hop in route.get("hops") or []:
        h = dict(hop)
        h.setdefault("from_name", name_map.get(h.get("from", ""), h.get("from", "")))
        hops.append(h)

    enriched["nodes"] = nodes
    enriched["hops"] = hops
    if len(node_ids) >= 2:
        try:
            enriched["mermaid"] = routing.mermaid_for_nodes(b, node_ids)
        except Exception:  # noqa: BLE001
            enriched["mermaid"] = None
    return _safe_json(enriched)


def _store_pathway_package(
    *,
    session_id: str,
    prompt: str,
    pathway_result: dict[str, Any],
    child_profile: dict[str, Any] | None = None,
    tract_context: dict[str, Any] | None = None,
    mermaid: str | None = None,
    caregiver_note: str | None = None,
    source: str = "agent",
) -> dict[str, Any]:
    """Enrich, register, and return a structured Recommended Pathway package."""
    enriched_result = dict(pathway_result)
    rec = _enrich_route(pathway_result.get("recommended"))
    alts = [
        r for r in (_enrich_route(a) for a in (pathway_result.get("alternatives") or [])) if r
    ]
    enriched_result["recommended"] = rec
    enriched_result["alternatives"] = alts

    primary_mermaid = mermaid or (rec.get("mermaid") if rec else None)

    pathway_id = f"pw-{uuid.uuid4().hex[:10]}"
    package = _safe_json(
        {
            "pathway_id": pathway_id,
            "session_id": session_id,
            "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "source": source,
            "prompt": prompt,
            "state": agent_config.STATE,
            "clock_days": agent_config.CLOCK_DAYS,
            "backend": pathway_result.get("backend") or get_backend().name,
            "pathway_result": enriched_result,
            "mermaid": primary_mermaid,
            "child_profile": child_profile,
            "tract_context": tract_context,
            "caregiver_note": caregiver_note,
        }
    )

    _PATHWAYS[pathway_id] = package
    while len(_PATHWAYS) > MAX_STORED_PATHWAYS:
        old_id, _ = _PATHWAYS.popitem(last=False)
        for sid, ids in list(_SESSION_PATHWAYS.items()):
            if old_id in ids:
                ids.remove(old_id)

    _SESSION_PATHWAYS.setdefault(session_id, []).append(pathway_id)
    return package


def _build_pathway_from_state(
    state: dict[str, Any],
    *,
    session_id: str,
    prompt: str,
    specialists_used: list[str],
    before_sig: str,
) -> tuple[dict[str, Any] | None, bool]:
    """Check session state after an agent turn and register a pathway if produced."""
    raw_result = state.get("latest_pathway_result")
    after_sig = json.dumps(_safe_json(raw_result), sort_keys=True) if raw_result else ""
    router_ran = "pathway_router" in specialists_used

    if raw_result and (router_ran or (after_sig and after_sig != before_sig)):
        caregiver = state.get("caregiver_note") if "family_comms" in specialists_used else None
        pkg = _store_pathway_package(
            session_id=session_id,
            prompt=prompt,
            pathway_result=raw_result,
            child_profile=state.get("child_profile"),
            tract_context=state.get("latest_tract_context"),
            mermaid=state.get("latest_pathway_mermaid"),
            caregiver_note=str(caregiver) if caregiver else None,
            source="agent",
        )
        return pkg, True

    # If family_comms ran on a follow-up turn, attach the caregiver note to the latest pathway.
    if "family_comms" in specialists_used and state.get("caregiver_note"):
        session_ids = _SESSION_PATHWAYS.get(session_id) or []
        if session_ids:
            latest = _PATHWAYS.get(session_ids[-1])
            if latest:
                latest["caregiver_note"] = str(state["caregiver_note"])
                return latest, False

    return None, False


def _sse(event_name: str, payload: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(_safe_json(payload), ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

app = FastAPI(
    title="First Milestones · NY IDEA Part C Assistant",
    description="Chat interface and Recommended Pathway workbench for First Milestones.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------------------------------------------------------------------------
# HTML pages
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------


@app.get("/api/health")
async def health() -> JSONResponse:
    backend_obj = get_backend()
    return JSONResponse(
        {
            "status": "ok",
            "app_name": "First Milestones",
            "state": agent_config.STATE,
            "backend": agent_config.BACKEND,
            "backend_detail": backend_obj.name,
            "model": agent_config.MODEL,
            "clock_days": agent_config.CLOCK_DAYS,
            "mcp_enabled": agent_config.BQ_MCP_ENABLED,
        }
    )


@app.get("/api/pathways/{pathway_id}")
async def get_pathway(pathway_id: str) -> JSONResponse:
    pkg = _PATHWAYS.get(pathway_id)
    if pkg is None:
        raise HTTPException(status_code=404, detail=f"Pathway '{pathway_id}' not found.")
    return JSONResponse(pkg)


@app.get("/api/sessions/{session_id}/pathways")
async def list_session_pathways(session_id: str) -> JSONResponse:
    sid = _clean_session_id(session_id)
    ids = _SESSION_PATHWAYS.get(sid) or []
    items = [_PATHWAYS[pid] for pid in ids if pid in _PATHWAYS]
    return JSONResponse({"session_id": sid, "pathways": items})


@app.delete("/api/sessions/{session_id}")
async def reset_session(session_id: str) -> JSONResponse:
    sid = _clean_session_id(session_id)
    async with _session_lock(sid):
        if sid in _CREATED_SESSIONS:
            try:
                await _SESSION_SERVICE.delete_session(
                    app_name=APP_NAME,
                    user_id=USER_ID,
                    session_id=sid,
                )
            except Exception:  # noqa: BLE001
                pass
            _CREATED_SESSIONS.discard(sid)
        _SESSION_PATHWAYS.pop(sid, None)
    return JSONResponse({"status": "reset", "session_id": sid})


@app.post("/api/demo/pathway")
async def demo_pathway(req: DemoPathwayRequest) -> JSONResponse:
    """Compute a real backend pathway immediately so users can test both UI modes."""
    sid = _clean_session_id(req.session_id)
    scenarios = {
        "bronx_speech": {
            "prompt": "Full brief: 22-month-old, speech delay, Spanish at home, Medicaid, no car, tract 36005019700.",
            "tract": "36005019700",
            "age": 22,
            "language": "Spanish",
            "medicaid": True,
            "concern": "Expressive Speech/Language",
            "vehicle": "no",
            "caregiver_note": (
                "**Español**\n"
                "¡Hola! Iniciamos la referencia de Intervención Temprana para su hijo/a de 22 meses. "
                "El equipo de coordinación de servicios se comunicará con usted esta semana para programar "
                "la evaluación del desarrollo sin costo (se acepta Medicaid y hay servicios bilingües disponibles). "
                "Estimamos completar la evaluación y el plan familiar en aproximadamente 5 a 6 semanas, "
                "dentro del plazo de 45 días. Por favor traiga su tarjeta de Medicaid y cualquier resultado de evaluación previa. "
                "Si necesita transporte, pregunte por transporte médico de Medicaid o visita a domicilio.\n\n"
                "**English**\n"
                "Hello! We have started your 22-month-old child's Early Intervention referral. "
                "Your service coordinator will reach out this week to schedule a developmental evaluation at no cost "
                "(Medicaid accepted, bilingual support available). We estimate completing the evaluation and family plan "
                "in about 5–6 weeks, within the 45-day timeline. Please bring your Medicaid card and any prior screening notes. "
                "If you need transportation, ask about Medicaid medical rides or a home visit.\n\n"
                "_Organisation names in this demo are 100% synthetic placeholders._"
            ),
        },
        "north_country_autism": {
            "prompt": "Route a 26-month-old, autism screen, Spanish at home, Medicaid, no car, tract 36089490900 (St. Lawrence County).",
            "tract": "36089490900",
            "age": 26,
            "language": "Spanish",
            "medicaid": True,
            "concern": "Social-Communication / Autism Screen",
            "vehicle": "no",
            "caregiver_note": None,
        },
        "aging_out_motor": {
            "prompt": "Urgent triage: 34-month-old, motor milestone delay, English at home, Medicaid, has car, tract 36005004200.",
            "tract": "36005004200",
            "age": 34,
            "language": "English",
            "medicaid": True,
            "concern": "Motor Milestone Delay",
            "vehicle": "yes",
            "caregiver_note": None,
        },
    }
    cfg = scenarios.get(req.scenario, scenarios["bronx_speech"])
    b = get_backend()
    packet = routing.check_referral_packet(
        b,
        cfg["tract"],
        cfg["age"],
        cfg["language"],
        cfg["medicaid"],
        cfg["concern"],
        family_has_vehicle=cfg["vehicle"],
    )
    tract_ctx = routing.tract_context(b, cfg["tract"])
    pathway_res = routing.find_compliant_pathways(
        b,
        cfg["tract"],
        cfg["medicaid"],
        cfg["language"],
        family_has_vehicle=cfg["vehicle"],
        child_age_months=cfg["age"],
    )

    pkg = _store_pathway_package(
        session_id=sid,
        prompt=cfg["prompt"],
        pathway_result=pathway_res,
        child_profile=packet["child_profile"],
        tract_context=tract_ctx,
        caregiver_note=cfg["caregiver_note"],
        source="instant_preview",
    )

    rec = pkg["pathway_result"].get("recommended")
    esc = pkg["pathway_result"].get("escalation")
    if rec:
        ch_labels = {
            "ehr_electronic_portal": "Electronic portal",
            "paper_fax": "Paper fax",
            "phone_voicemail": "Phone / voicemail",
        }

        def _clean_org(name: str) -> str:
            cleaned = re.sub(r"\s*\[Synthetic\]\s*", " ", str(name or ""), flags=re.I)
            return re.sub(r"^Synthetic\s+", "", cleaned, flags=re.I).strip()

        est_days = round(float(rec["est_total_days"]))
        spare_days = round(float(rec["days_to_spare"]))
        eval_mi = (
            f"{rec['eval_hub_km'] * 0.621371:.1f} miles"
            if rec.get("eval_hub_km") is not None and rec["eval_hub_km"] * 0.621371 < 10
            else (f"{round(rec['eval_hub_km'] * 0.621371)} miles" if rec.get("eval_hub_km") is not None else "nearby")
        )
        hops_md = "\n".join(
            f"| {i} | {_clean_org(h['from_name'])} → {_clean_org(h['to_name'])} | {ch_labels.get(h['usual_channel'], h['usual_channel'])} | ~{round(float(h['est_days']))} days | Day {round(float(h['cumulative_days']))} of {agent_config.CLOCK_DAYS} |"
            for i, h in enumerate(rec["hops"], start=1)
        )
        esc_line = (
            "\n\n> **Transportation Support Needed:** " + "; ".join(esc["options"])
            if esc
            else ""
        )
        aging_line = (
            "\n\n> **Urgent — Approaching Age 3:** Child is 33+ months old. Start the preschool (Part B) transition conference and notify the school district now."
            if packet["child_profile"].get("aging_out_urgent")
            else ""
        )
        reply = (
            f"### Care Path Summary · {tract_ctx.get('county', cfg['tract'])}\n\n"
            f"Found a verified care path that completes in **~{est_days} days** "
            f"(about **{spare_days} days under** the 45-day deadline), with the evaluation center **{eval_mi}** from home. "
            f"The full interactive step-by-step path, alternatives, and caregiver details are appended below.\n\n"
            "| Step | Handoff | How Sent | Est. Time | Running Total |\n"
            "|---:|---|---|---:|---:|\n"
            f"{hops_md}"
            f"{aging_line}{esc_line}\n\n"
            "_Demo note: provider and agency names are synthetic placeholders; neighborhood indicators are real US Census ACS data._"
        )
    else:
        reply = "No local option fits within the 45-day deadline for this scenario. Recommended escalation options are shown in the Care Path panel below."

    return JSONResponse(
        {
            "prompt": cfg["prompt"],
            "reply": reply,
            "session_id": sid,
            "specialists": [
                {"name": "intake_agent", "label": "Intake Check"},
                {"name": "pathway_router", "label": "Care Path"},
            ],
            "tool_calls": [
                {"name": "check_referral_packet", "args": {"home_tract_geoid": cfg["tract"], "child_age_months": cfg["age"]}},
                {"name": "get_tract_context", "args": {"home_tract_geoid": cfg["tract"]}},
                {"name": "find_compliant_pathways", "args": {"home_tract_geoid": cfg["tract"], "home_language": cfg["language"]}},
            ],
            "pathway": pkg,
            "pathway_id": pkg["pathway_id"],
            "is_new_pathway": True,
        }
    )


async def _run_agent_turn(
    message: str,
    session_id: str,
    on_event: Any = None,
) -> dict[str, Any]:
    """Execute one user turn on `root_agent` and return reply + structured pathway."""
    sid = _clean_session_id(session_id)
    async with _session_lock(sid):
        await _ensure_session(sid)
        pre_session = await _SESSION_SERVICE.get_session(
            app_name=APP_NAME,
            user_id=USER_ID,
            session_id=sid,
        )
        pre_state = dict(pre_session.state) if pre_session and pre_session.state else {}
        before_raw = pre_state.get("latest_pathway_result")
        before_sig = json.dumps(_safe_json(before_raw), sort_keys=True) if before_raw else ""

        runner = Runner(
            agent=root_agent,
            app_name=APP_NAME,
            session_service=_SESSION_SERVICE,
        )

        content = genai_types.Content(
            role="user",
            parts=[genai_types.Part.from_text(text=message.strip())],
        )

        tool_calls: list[dict[str, Any]] = []
        specialists_used: list[str] = []
        final_chunks: list[str] = []
        fallback_chunks: list[str] = []

        try:
            async for event in runner.run_async(
                user_id=USER_ID,
                session_id=sid,
                new_message=content,
            ):
                get_fcs = getattr(event, "get_function_calls", None)
                if callable(get_fcs):
                    for fc in get_fcs() or []:
                        name = getattr(fc, "name", "unknown")
                        args = _safe_json(getattr(fc, "args", {}) or {})
                        tool_calls.append({"name": name, "args": args})
                        if name in SPECIALIST_META and name not in specialists_used:
                            specialists_used.append(name)
                        if on_event is not None:
                            meta = SPECIALIST_META.get(
                                name,
                                {"label": name.replace("_", " ").title(), "verb": f"Running {name}"},
                            )
                            await on_event(
                                "activity",
                                {
                                    "name": name,
                                    "label": meta["label"],
                                    "verb": meta["verb"],
                                    "status": "running",
                                },
                            )

                get_frs = getattr(event, "get_function_responses", None)
                if callable(get_frs):
                    for fr in get_frs() or []:
                        name = getattr(fr, "name", "unknown")
                        if on_event is not None:
                            meta = SPECIALIST_META.get(
                                name,
                                {"label": name.replace("_", " ").title(), "verb": f"Completed {name}"},
                            )
                            await on_event(
                                "activity",
                                {
                                    "name": name,
                                    "label": meta["label"],
                                    "verb": meta["verb"],
                                    "status": "done",
                                },
                            )

                ev_content = getattr(event, "content", None)
                parts = getattr(ev_content, "parts", None) or []
                text_parts = [
                    getattr(p, "text", "")
                    for p in parts
                    if getattr(p, "text", None) and not getattr(p, "thought", False)
                ]
                if text_parts:
                    joined = "\n".join(t.strip() for t in text_parts if t.strip())
                    if joined:
                        fallback_chunks.append(joined)
                        is_final = getattr(event, "is_final_response", None)
                        if callable(is_final) and is_final():
                            final_chunks.append(joined)
        finally:
            await runner.close()

        reply = (
            "\n\n".join(final_chunks).strip()
            if final_chunks
            else (fallback_chunks[-1] if fallback_chunks else "Completed request with no text output.")
        )

        post_session = await _SESSION_SERVICE.get_session(
            app_name=APP_NAME,
            user_id=USER_ID,
            session_id=sid,
        )
        post_state = dict(post_session.state) if post_session and post_session.state else {}
        pathway_pkg, is_new = _build_pathway_from_state(
            post_state,
            session_id=sid,
            prompt=message,
            specialists_used=specialists_used,
            before_sig=before_sig,
        )

        return {
            "reply": reply,
            "session_id": sid,
            "specialists": [
                {"name": s, "label": SPECIALIST_META.get(s, {}).get("label", s)}
                for s in specialists_used
            ],
            "tool_calls": _safe_json(tool_calls),
            "pathway": pathway_pkg,
            "pathway_id": pathway_pkg["pathway_id"] if pathway_pkg else None,
            "is_new_pathway": is_new,
        }


@app.post("/api/chat")
async def chat_json(req: ChatRequest) -> JSONResponse:
    try:
        result = await _run_agent_turn(req.message, req.session_id)
        return JSONResponse(_safe_json(result))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Chat request failed: %s", exc)
        return JSONResponse(
            status_code=500,
            content={
                "error": str(exc),
                "error_type": type(exc).__name__,
                "hint": "Check agent/.env credentials (GOOGLE_API_KEY or Vertex AI ADC) and restart the server.",
            },
        )


@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest, request: Request) -> StreamingResponse:
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def on_event(event_name: str, payload: dict[str, Any]) -> None:
        await queue.put(_sse(event_name, payload))

    async def worker() -> None:
        try:
            await queue.put(_sse("start", {"session_id": _clean_session_id(req.session_id)}))
            result = await _run_agent_turn(req.message, req.session_id, on_event=on_event)
            await queue.put(_sse("done", result))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Streaming chat failed: %s", exc)
            await queue.put(
                _sse(
                    "error",
                    {
                        "error": str(exc),
                        "error_type": type(exc).__name__,
                        "hint": "Check agent/.env credentials (GOOGLE_API_KEY or Vertex AI ADC) and try again.",
                    },
                )
            )
        finally:
            await queue.put(None)

    task = asyncio.create_task(worker())

    async def event_generator():
        try:
            while True:
                if await request.is_disconnected():
                    task.cancel()
                    break
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
