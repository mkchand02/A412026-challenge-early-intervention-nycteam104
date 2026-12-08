"""Tests for the dynamic provider language directory and multi-language routing."""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ["A4I_BACKEND"] = "local"
os.environ.setdefault("A4I_STATE", "NY")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import config, tools  # noqa: E402
from agent.backend import get_backend  # noqa: E402

BRONX_TRACT = "36005019700"


def test_language_directory_overview():
    out = tools.query_provider_language_directory()
    assert "available_languages" in out
    langs = out["available_languages"]
    assert "English" in langs
    assert "Spanish" in langs
    assert "Mandarin" in langs
    assert "Portuguese" in langs
    assert out["total_language_records"] > 0


def test_query_specific_language():
    mandarin = tools.query_provider_language_directory(language="Mandarin")
    assert mandarin["language"] == "Mandarin"
    assert mandarin["providers_count"] >= 3
    assert mandarin["breakdown_by_role"].get("Multidisciplinary_Eval_Hub", 0) >= 1
    assert mandarin["breakdown_by_role"].get("Part_C_Intake_Coordinator", 0) >= 1

    spanish = tools.query_provider_language_directory(language="Spanish")
    assert spanish["language"] == "Spanish"
    assert spanish["providers_count"] >= 15


def test_query_unsupported_language_flags_coverage_gap():
    russian = tools.query_provider_language_directory(language="Russian")
    assert russian["providers_count"] == 0
    assert russian["coverage_gap_warning"] is not None
    assert "tele-assessment" in russian["coverage_gap_warning"]


def test_query_provider_id_languages():
    hub18 = tools.query_provider_language_directory(provider_id="SYN-PROV-NY-018")
    assert hub18["provider_id"] == "SYN-PROV-NY-018"
    assert "English" in hub18["supported_languages"]
    assert "Spanish" in hub18["supported_languages"]
    assert "Mandarin" in hub18["supported_languages"]


def test_mandarin_routing_finds_compliant_route():
    out = tools.find_compliant_pathways(
        home_tract_geoid=BRONX_TRACT,
        needs_medicaid=True,
        home_language="Mandarin",
        family_has_vehicle="yes",
    )
    rec = out["recommended"]
    assert rec is not None, "Mandarin-speaking family in Bronx should have a compliant route"
    assert rec["est_total_days"] <= config.CLOCK_DAYS
    # All nodes along the recommended pathway must support Mandarin
    b = get_backend()
    for n in rec["node_ids"][1:]:
        assert "Mandarin" in b.supported_languages_for_provider(n)


def test_unsupported_language_escalates():
    out = tools.find_compliant_pathways(
        home_tract_geoid=BRONX_TRACT,
        needs_medicaid=True,
        home_language="Russian",
        family_has_vehicle="yes",
    )
    assert out["recommended"] is None
    assert out["escalation"]["status"] == "NO_COMPLIANT_LOCAL_ROUTE"
    assert any("Russian" in opt for opt in out["escalation"]["options"])


def test_dynamic_register_language_unlocks_new_pathway():
    import uuid
    b = get_backend()
    test_lang = f"Lang_{uuid.uuid4().hex[:6]}"
    # Before registration: language is not supported by any provider
    assert len(b.providers_for_language(test_lang)) == 0

    # Register for Lockport cluster: Clinic 01, Coord 09, Hub 17, Vendor 28
    pids = ["SYN-PROV-NY-001", "SYN-PROV-NY-009", "SYN-PROV-NY-017", "SYN-PROV-NY-028"]
    for pid in pids:
        res = tools.register_provider_language(
            provider_id=pid,
            language=test_lang,
            proficiency_level="Certified Bilingual Specialist",
            service_scope="Evaluation & Therapy",
            notes="Newly recruited clinical team",
        )
        assert res["status"] == "success"

    # Now verify the table has this language
    creole_info = tools.query_provider_language_directory(language=test_lang)
    assert creole_info["providers_count"] == 4
    assert creole_info["network_coverage_complete"] is True

    try:
        # Now routing for this language finds a verified route!
        out = tools.find_compliant_pathways(
            home_tract_geoid="36063022901",  # Lockport / Niagara County tract
            needs_medicaid=True,
            home_language=test_lang,
            referring_clinic_id="SYN-PROV-NY-001",
        )
        assert out["recommended"] is not None
        assert out["recommended"]["node_ids"] == pids
    finally:
        # Cleanup temporary test language from parquet and backend cache
        path = config.DATA_DIR / "provider_language_capabilities.parquet"
        if path.exists():
            import pandas as pd
            df = pd.read_parquet(path)
            df = df[df["language"] != test_lang]
            df.to_parquet(path, index=False)
            b.clear_language_cache()


if __name__ == "__main__":
    failures = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:
                failures += 1
                print(f"FAIL {name}: {type(e).__name__}: {e}")
    sys.exit(1 if failures else 0)
