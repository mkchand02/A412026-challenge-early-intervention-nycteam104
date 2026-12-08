"""Automated verification suite for Challenge 04 + Google ADK Agent (`dds_triage_agent`)."""

from pathlib import Path
import unittest

from adk_bridge import get_adk_status, process_adk_turn
from agent_engine import compute_outreach_priorities, default_session_state, get_initial_bootstrap
from dds_triage_agent.agent import ADK_TOOLS, AGENT_NAME
from dds_triage_agent.tools import (
    audit_regional_bottleneck_hub,
    lookup_neighborhood_and_providers,
    rank_outreach_screening_neighborhoods,
    route_child_referral_45d,
)


class TestChallenge04AndADK(unittest.TestCase):
    def test_adk_package_and_tools_direct(self):
        self.assertEqual(AGENT_NAME, "dds_early_intervention_triage_agent")
        self.assertEqual(len(ADK_TOOLS), 4)

        r1 = route_child_referral_45d(
            geoid="93706",
            age_months=20,
            language="Spanish",
            medicaid_mco="CalViva Medicaid MCO",
            disciplines_csv="Developmental,SLP",
        )
        self.assertEqual(r1["status"], "success")
        self.assertTrue(r1["recommended_45d_route"]["clears_45d"])

        r2 = audit_regional_bottleneck_hub(2, 4)
        self.assertEqual(
            r2["primary_bottleneck_hub_to_fix_first"]["node_id"], "hub-cv-fax-clearinghouse"
        )

        r3 = rank_outreach_screening_neighborhoods(3)
        self.assertEqual(len(r3["priority_sites"]), 3)
        self.assertEqual(r3["priority_sites"][0]["geoid"], "93640")

        r4 = lookup_neighborhood_and_providers("Valley Oak")
        self.assertTrue(any("Valley Oak" in p["node_name"] for p in r4["matched_provider_nodes"]))

    def test_adk_bridge_freeform_prompts(self):
        # Greeting / Help
        greet = process_adk_turn("hello")
        self.assertIn("dds_early_intervention_triage_agent", greet["assistant_reply"])

        # Provider inspection
        prov = process_adk_turn("why does Valley Oak keep bouncing?")
        self.assertIn("Valley Oak", prov["assistant_reply"])
        self.assertEqual(prov["tool_calls"][0]["tool"], "adk:lookup_neighborhood_and_providers")

        # Caregiver note
        note_turn = process_adk_turn("give me the caregiver note in Spanish")
        self.assertIn("Español", note_turn["assistant_reply"])

        # Multi-turn referral update
        s0 = default_session_state()
        t1 = process_adk_turn(
            "16-month-old in Selma 93662 needs Spanish OT and speech under Anthem Medi-Cal, no car",
            session_state=s0,
        )
        self.assertEqual(t1["session_state"]["geoid"], "93662")
        self.assertEqual(t1["session_state"]["age_months"], 16)
        self.assertEqual(t1["session_state"]["medicaid_mco"], "Anthem Medi-Cal MCO")
        self.assertTrue(t1["session_state"]["require_home_visit"])
        self.assertIn("OT", t1["session_state"]["disciplines"])
        self.assertTrue(t1["brief"]["section_2_recommended_45d_route"]["clears_45d"])

    def test_five_part_deliverable_and_bigquery_files(self):
        status = get_adk_status()
        self.assertEqual(status["agent_name"], "dds_early_intervention_triage_agent")

        turn = get_initial_bootstrap()["initial_turn"]
        brief = turn["brief"]
        self.assertTrue(len(brief["section_1_traced_paths"]["broken_multi_hop_chain"]["hops"]) >= 3)
        self.assertIsNotNone(brief["section_2_recommended_45d_route"])
        self.assertIsNotNone(brief["section_3_regional_bounce_hub"])
        self.assertTrue(brief["section_4_equity_audit"]["audit_passed"])
        self.assertIn("45", brief["section_5_caregiver_action_note"]["english"])

        bq_dir = Path(__file__).parent / "bigquery"
        self.assertIn(
            "CREATE OR REPLACE PROPERTY GRAPH",
            (bq_dir / "02_property_graph.sql").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
