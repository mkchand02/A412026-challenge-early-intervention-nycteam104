"""Tests for the First Milestones web UI server and dual pathway views."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

os.environ["A4I_BACKEND"] = "local"
os.environ.setdefault("A4I_STATE", "NY")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from agent import routing  # noqa: E402
from agent.backend import get_backend  # noqa: E402
from web import server  # noqa: E402

client = TestClient(server.app)


def test_html_routes_and_static_assets():
    resp = client.get("/")
    assert resp.status_code == 200
    assert "First Milestones" in resp.text

    for asset in ("/static/styles.css", "/static/pathway-renderer.js", "/static/app.js"):
        resp = client.get(asset)
        assert resp.status_code == 200, f"{asset} returned {resp.status_code}"


def test_health_endpoint():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["app_name"] == "First Milestones"
    assert data["clock_days"] == 45


def test_demo_pathways_and_pathway_lookup():
    sid = "test_ui_session"
    for scenario in ("bronx_speech", "north_country_autism", "aging_out_motor"):
        resp = client.post("/api/demo/pathway", json={"scenario": scenario, "session_id": sid})
        assert resp.status_code == 200
        body = resp.json()
        assert body["is_new_pathway"] is True
        pid = body["pathway_id"]
        assert pid.startswith("pw-")

        # Ensure human-readable demo reply avoids leaking raw enum/channel tokens.
        assert "ehr_electronic_portal" not in body["reply"]
        assert "COMPLIANT_BUT_TRANSPORT_BARRIER" not in body["reply"]
        assert "local_parquet_offline" not in body["reply"]

        # Ensure audit_* demographic columns never appear in pathway payloads.
        assert "audit_" not in json.dumps(body["pathway"])

        # Standalone New Window endpoint fetches the exact same pathway by ID.
        fetch = client.get(f"/api/pathways/{pid}")
        assert fetch.status_code == 200
        pkg = fetch.json()
        assert pkg["pathway_id"] == pid
        rec = pkg["pathway_result"]["recommended"]
        assert rec is not None
        assert len(rec["nodes"]) == len(rec["node_ids"])
        assert all("name" in n and "role_label" in n for n in rec["nodes"])
        assert "graph LR" in (pkg["mermaid"] or "")

        if scenario == "north_country_autism":
            assert pkg["pathway_result"]["escalation"]["status"] == "COMPLIANT_BUT_TRANSPORT_BARRIER"
        if scenario == "aging_out_motor":
            assert pkg["child_profile"]["aging_out_urgent"] is True

    # Session lists all 3 pathways, and DELETE resets cleanly.
    listed = client.get(f"/api/sessions/{sid}/pathways")
    assert listed.status_code == 200
    assert len(listed.json()["pathways"]) == 3

    reset = client.delete(f"/api/sessions/{sid}")
    assert reset.status_code == 200
    assert client.get(f"/api/sessions/{sid}/pathways").json()["pathways"] == []


def test_build_pathway_from_state_handles_router_and_followup_comms():
    b = get_backend()
    raw = routing.find_compliant_pathways(b, "36005019700", True, "Spanish", family_has_vehicle="no")
    state = {
        "latest_pathway_result": raw,
        "child_profile": {"home_tract_geoid": "36005019700", "child_age_months": 22},
        "latest_tract_context": routing.tract_context(b, "36005019700"),
    }
    pkg, is_new = server._build_pathway_from_state(
        state,
        session_id="state_test",
        prompt="Route Bronx child",
        specialists_used=["intake_agent", "pathway_router"],
        before_sig="",
    )
    assert is_new is True
    assert pkg is not None
    assert pkg["caregiver_note"] is None

    # Follow-up turn invokes only family_comms; note attaches without creating a duplicate route.
    state["caregiver_note"] = "English & Spanish caregiver note"
    before_sig = json.dumps(server._safe_json(raw), sort_keys=True)
    updated, is_new_2 = server._build_pathway_from_state(
        state,
        session_id="state_test",
        prompt="Write caregiver note",
        specialists_used=["family_comms"],
        before_sig=before_sig,
    )
    assert is_new_2 is False
    assert updated is not None
    assert updated["pathway_id"] == pkg["pathway_id"]
    assert updated["caregiver_note"] == "English & Spanish caregiver note"


if __name__ == "__main__":
    failures = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    sys.exit(1 if failures else 0)
