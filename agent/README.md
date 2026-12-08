# Challenge 04 — Early Intervention & Developmental Screening Triage Agent

**Department of Developmental Services (DDS) Working Triage & Routing Assistant** powered by **Google Cloud BigQuery Property Graphs (`CREATE OR REPLACE PROPERTY GRAPH` + variable-length ISO GQL)** and **U.S. Census ACS Under-5 Poverty & Part C Screening Gap Demographics**.

## Challenge 04 Requirements Coverage

| Requirement | Implementation |
|---|---|
| **Mission: Conversational DDS Intake Assistant (Not a static dashboard)** | Stateful multi-turn working conversation (`/api/chat` + [agent_engine.py](agent_engine.py)) that updates child referral constraints mid-conversation, queries neighborhood demographics + the live referral graph, and identifies **who to ask when a referral changes at the last minute**. |
| **Track 1 — Today's Referral** | Routes a 20-month-old needing bilingual Spanish developmental + speech evaluation under Medicaid (`CalViva` / `Anthem`) from their neighborhood (`93706` West Fresno, `93640` Mendota, etc.) inside the 45-day IDEA Part C clock. |
| **Track 2 — This Quarter's Audit** | Variable-length `{2,4}`-hop ISO GQL audit across 484 referrals exposing **Central Valley Paper-Fax Intake Hub** (`77.8%` of regional >45-day breaches via its 84-case bounce loop with *Valley Oak Pediatric Diagnostics*). |
| **Track 3 — This Outreach Season** | Joins Census ACS Under-5 Poverty (`B17001`), Spanish LEP (`C16002`), and Part C Screening Deficit with `{1,2}`-hop `<=45-day` evaluator capacity so mobile screening surges route directly to verified teams. |
| **Required Differentiator: BigQuery Property Graphs** | Full DDL + `CREATE OR REPLACE PROPERTY GRAPH dds_ei.referral_network` + variable-length `{1,3}` and `{2,4}` ISO GQL queries in `bigquery/` (`01_ddl_and_seed_tables.sql`, `02_property_graph.sql`, `03_iso_gql_tracks.sql`), inspected live on every agent turn. |
| **Deliverable ("You in hand"): 45-Day Pathway & Bottleneck Brief** | 1. Visual SVG multi-hop referral paths (*shown rather than described*)<br>2. Recommended `<=45-day` route + named last-minute warm-handoff contact<br>3. Regional bounce hub to fix first<br>4. Post-output equity audit (*who the bottlenecks land on*)<br>5. Plain-language Caregiver Action Note (English + Español) |

## Quick Start

```bash
cd /Users/ankitsoni/.gemini/antigravity/scratch/ei-referral-chain-agent
python3 test_agent.py
python3 server.py --port 8765
```

Open **http://127.0.0.1:8765** in your browser.
