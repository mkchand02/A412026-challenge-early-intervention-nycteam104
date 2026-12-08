# First Milestones, New York: agent design plan

**State:** New York (`FIPS 36`) · **Primary track:** 🧭 Today's toddler referral · **Supporting track:** 🕸️ Network audit

> *"We coordinate IDEA Part C Early Intervention in **New York**. When **a Spanish-speaking, Medicaid-covered
> Bronx toddler with no family car** arrives, flat waitlists hide **paper-fax bounces at intake coordinators
> 011 and 012** across multi-hop referrals. Here is the <=45-day route our graph finds, and here is the
> regional bounce hub we fix first."*

All providers (`SYN-PROV-NY-*`), agencies (`SYN-PARTC-NY-*`) and referral chains are **100% synthetic**.
ACS tract data is real Census data. NSCH data is statewide only.

---

## 1. What the NY data tells us (from `data/*.parquet`, NY slice)

| Fact | Value | Design consequence |
|---|---|---|
| CareNodes | 8 clinics, 4 intake coordinators (009–012), 8 eval hubs, 10 therapy vendors | Every route goes through one of only 4 coordinators, so coordinators are the place to fix |
| Chains | 44 total: 26 of 4 hops, 9 of 3 hops, 9 of 2 hops; **26 breach 45 days** | Breaches come from long chains, so the tools need variable-length `-{2,4}->` traversal |
| Coordinators | 011: 7 breaches, 189 child-days over 45 · 012: 7 / 194 · 009: 6 / 147 · 010: 6 / 160 | 011 and 012 look fine in the flat table (5–6 days internal wait) but lead the breach count. **This is the bounce hub story** |
| Flat-sort decoys | Eval hub 016 (waitlist 81, *not bilingual*) and therapy vendor 025 (waitlist 80) | Show the "naive sort blames 016/025" contrast in the brief |
| Channels | paper_fax averages 19.3 days per hop · e-portal 13.3 · phone 11.4 | Counterfactual: switch fax to e-referral, saving about 6 days per hop |
| Bounce reasons | 18 × "Evaluator Waitlist / Bilingual Slot Unavailable" · 8 × "Therapy Cap / Medicaid Credential Hold" | The bilingual pre-check is the second lever |
| Bilingual eval hubs | 013, 015, 017, 018, 019, 020 (014 and 016 are not) | Hard filter for Spanish-speaking families |
| Geography | Chains come from Bronx `36005`, St. Lawrence `36089`, Delaware `36025`. Agencies: Metro North (Bronx), North Country, Western NY | Demo both urban Bronx strain and rural North Country distance |
| Zero-vehicle | Tracts range 0%–86% (median 14%) | Transport guardrail matters most in the Bronx |
| Ages | 9–32 months; **no historical case is 33 months or older** | Aging-out triage only applies to incoming children. Say so honestly |
| Early equity signal | Breached chains: mean poverty 21.8%, no-vehicle 32.3%. On-time chains: 23.9%, 38.7% | Breaches do **not** obviously fall more on poorer tracts in this extract. Report it as found and don't force a narrative. Re-check on BigQuery |

---

## 2. Architecture

The existing code has one agent with six tools. We split it into a **root orchestrator with five sub-agents**. This is not just for show: it makes the bias rule structural. The routing agent cannot see `audit_*` columns, because no tool it holds returns them.

```
                         ┌───────────────────────────────┐
   coordinator  ───────▶ │  first_milestones (root)       │  LlmAgent, routes by intent,
   (adk web / UI)        │  assembles the 45-Day Brief    │  owns session state
                         └──┬──────┬──────┬──────┬──────┬─┘
                            │      │      │      │      │   transfer_to_agent
          ┌─────────────────┘      │      │      │      └────────────────┐
          ▼                        ▼      ▼      ▼                       ▼
 ┌────────────────┐  ┌──────────────────┐ ┌──────────────────┐ ┌──────────────┐ ┌──────────────────┐
 │ intake_agent   │  │ pathway_router   │ │ network_auditor  │ │ equity_auditor│ │ family_comms     │
 │ packet check,  │  │ <=45d route for  │ │ breached chains, │ │ post-output   │ │ EN + ES caregiver│
 │ aging-out flag │  │ ONE child        │ │ bounce hubs,     │ │ audit_* join  │ │ note (no tools)  │
 │                │  │                  │ │ counterfactuals  │ │               │ │                  │
 └───────┬────────┘  └────────┬─────────┘ └────────┬─────────┘ └──────┬────────┘ └──────────────────┘
         │                    │                    │                  │
  check_referral_packet  find_compliant_pathways  trace_breached_chains  equity_audit
  get_tract_context      get_tract_context        find_bounce_hubs       BigQuery MCP (read-only)
                         render_pathway_diagram   simulate_hub_fix
                                                  BigQuery MCP (read-only)
                                  │                    │                  │
                                  └──────── BigQuery: a4i_early_intervention.ReferralGraph (ISO GQL) ┘
```

### Agents

| Agent | Type | Job | Tools | Writes to state (`output_key`) |
|---|---|---|---|---|
| `first_milestones` (root) | `LlmAgent` | Classifies the request (route a child, audit the network, equity, caregiver note) and delegates to a sub-agent. For "full brief" requests it runs the brief pipeline (below). Holds the data-honesty rules. | none (only `transfer_to_agent`) | none |
| `intake_agent` | `LlmAgent` | Collects and validates tract GEOID (11-char string), age in months, home language, Medicaid status and concern domain. Flags missing packet items **before** routing. Flags aging-out at 33 months or older. | `check_referral_packet` *(new)*, `get_tract_context` | `child_profile` |
| `pathway_router` | `LlmAgent` | Finds a <=45-day Clinic → Coordinator → Eval Hub → Vendor route for the child in `child_profile`. Explains rejected alternatives and the transport guardrail. | `find_compliant_pathways`, `get_tract_context`, `render_pathway_diagram` *(new)* | `recommended_route` |
| `network_auditor` | `LlmAgent` | Traces breached chains (correlated on `case_chain_id`), ranks bounce hubs, contrasts them with the flat-table view, and simulates single fixes. | `trace_breached_chains`, `find_bounce_hubs`, `simulate_hub_fix`, BigQuery MCP | `bounce_hub_finding` |
| `equity_auditor` | `LlmAgent` | **Post-output only.** Compares breached and on-time chains by poverty, zero-vehicle rate and `audit_*` shares, and checks whether recommended routes send zero-vehicle families far away. | `equity_audit`, BigQuery MCP | `equity_finding` |
| `family_comms` | `LlmAgent` | Writes a warm, plain-language English + Spanish note from `recommended_route` only. No jargon, no provider waitlist numbers. | none | `caregiver_note` |

### Brief pipeline ("give me the full brief for this child")

A `SequentialAgent` named `brief_pipeline` runs
`intake_agent → pathway_router → network_auditor → equity_auditor → family_comms`. Each step reads the previous step's result from state. The root then formats the **45-Day Pathway & Bottleneck Brief**:

1. Traced route: a hop table plus a Mermaid diagram (channel, days, cumulative / 45)
2. Why not the alternatives (rejected counts, bounce-prone coordinators avoided)
3. Top regional bounce hub and the single fix that saves the most child-days
4. Equity Audit numbers
5. Caregiver note (EN/ES)
6. Synthetic-data disclaimer

Ad hoc questions skip the pipeline and go straight to one sub-agent.

### Guardrails enforced in code, not just in prompts

| Rule | Where |
|---|---|
| Routes over 45 days, or missing a required Medicaid / bilingual / Part C enrollment match, are never returned | `routing.build_pathways` (exists) |
| `audit_*` never reaches routing | Only `equity_audit` selects them, and only `equity_auditor` holds that tool. The router has **no** MCP toolset, so it can't run ad hoc SQL either |
| `limited_english_rate` never used | Not selected in `TRACT_SQL`. `check_referral_packet` takes language from the family |
| NSCH 6x grain | No tool joins NSCH to tracts. Any statewide NSCH use is filtered to one stratum |
| Recommended route must come from tool output | `after_agent_callback` on `pathway_router` checks that the route's provider IDs match `find_compliant_pathways` output stored in state; otherwise it replaces the answer with an escalation |
| No compliant route → honest escalation | Router returns the `escalation` field: tele-assessment, home-based evaluation, Medicaid transportation |

---

## 3. New tools to add

| Tool | Module | Purpose | Score it targets |
|---|---|---|---|
| `check_referral_packet(home_tract_geoid, child_age_months, home_language, has_medicaid, concern_domain, referring_clinic_id)` | `tools.py` (pure Python) | Returns `missing_fields`, `aging_out_urgent` (33 months or older), `months_left_in_part_c`, a GEOID format check, and whether the referring clinic is bilingual. The README's "add-on we'd build" | Bonus (aging-out triage), Rigor |
| `render_pathway_diagram(route)` | `tools.py` | Returns a Mermaid `graph LR` of a route (or a breached chain against its fixed version) with day labels and a red 45-day marker | Craft (visual multi-hop path on screen) |
| *(optional)* `compare_routes_before_after(chain_id)` | `routing.py` | One breached historical chain next to the best compliant route from the same tract, e.g. "4-hop fax bounce of 70 days becomes a 2-hop 24-day e-route" | Craft, Impact |

The existing tools are already split this way: graph queries in `queries.py`, logic in `routing.py`, offline mode in `local_backend.py`.

---

## 4. Code layout after the refactor

```
agent/
  agent.py              root_agent (orchestrator) + brief_pipeline wiring
  subagents/
    intake.py           intake_agent
    router.py           pathway_router + after_agent_callback guard
    auditor.py          network_auditor
    equity.py           equity_auditor
    comms.py            family_comms
  prompts.py            shared working RULES block + per-agent instructions
  tools.py              existing 6 tools + check_referral_packet + render_pathway_diagram
  routing.py / queries.py / local_backend.py / config.py   (unchanged, extended)
  sql/create_graph.sql
```

`root_agent` must stay exported from `agent/agent.py` so `adk web` and `adk deploy cloud_run` keep working.

---

## 5. Demo script (the 3-minute video)

1. **3:15pm, Bronx** · *"22-month-old, speech delay, Spanish at home, Medicaid, no car, tract 36005019700."*
   The intake agent confirms the facts, then the router shows the route table and diagram (≤45 days, bilingual eval hub, distance). Show the transport flag.
2. **Why not the obvious ones?** Routes through paper-fax coordinators and non-bilingual hub 016 are rejected.
3. **Where are cases bouncing?** The auditor traces 4-hop breached chains and shows 011/012 against the flat-sort decoys 016/025.
4. **One fix?** `simulate_hub_fix` ranks coordinators and states the breaches avoided and child-days saved.
5. **Who bears it?** Equity Audit numbers, stated honestly even if the gap is small or reversed.
6. **Caregiver note** in Spanish and English.
7. Closing card: synthetic-data disclaimer.

**UI choice:** use `adk web` while building. For the video, use `adk deploy cloud_run --with_ui` plus Mermaid rendering, or the custom UI if the front-end lane finishes it. Justification: the users are internal coordinator staff.

---

## 6. Build order (about 4.5 hours)

| When | Agent lane | Data lane | Front end / story |
|---|---|---|---|
| 0:00–0:45 | Run the existing single agent offline (`A4I_BACKEND=local`) as the baseline | `bash scripts/load.sh NY`, `create_graph.sql`, run notebook §12 integrity checks | Mock the brief JSON; start the deck with the NY scenario sentence |
| 0:45–2:00 | Split into sub-agents + `prompts.py`; add `check_referral_packet` | Check GQL results against the offline numbers in §1 (26 breaches, 011/012) | Render hop table + Mermaid |
| 2:00–3:00 | `brief_pipeline`, router guard callback, `render_pathway_diagram`; **deploy to Cloud Run early** | Equity Audit on BigQuery; write up the two data traps | Point the UI at the deployed endpoint |
| 3:00–4:00 | Counterfactual polish, before/after comparison | Record numbers for the deck | Record the video on the deployed BigQuery backend (not offline) |
| 4:00–4:30 | Freeze and buffer | | Submit the 4 artifacts |

**Fallback:** if the multi-agent split is unstable by 2:30, ship the existing single agent. It already meets every hard requirement. Add only the two new tools to it.

---

## 7. Open risks

- **Sub-agent transfer loops** with `gemini-2.5-flash`: keep sub-agent instructions short, and set `disallow_transfer_to_peers=True` so only the root routes.
- **BigQuery MCP auth on Cloud Run**: the service account needs `roles/mcp.toolUser`. The custom tools don't depend on MCP (`A4I_BQ_MCP_ENABLED=false` is the kill switch).
- **Offline numbers vs BigQuery numbers**: offline mode enumerates paths in pandas. Always record the demo on the BigQuery Graph backend and show its `backend` field.

---

## 8. Implementation status (branch `shu-agent-dev`)

Built from scratch. The earlier "existing code" referenced above was only stale `__pycache__` files.

| File | What it holds |
|---|---|
| `agent.py` | `root_agent` (`first_milestones`). It calls the 5 specialists through `AgentTool` |
| `subagents.py` | `intake_agent`, `pathway_router` (+ `verify_recommended_route` guard), `network_auditor`, `equity_auditor`, `family_comms` |
| `tools.py` | ADK function tools: `check_referral_packet`, `get_tract_context`, `find_compliant_pathways`, `render_pathway_diagram`, `trace_breached_chains`, `find_bounce_hubs`, `simulate_hub_fix`, `equity_audit` |
| `routing.py` | Routing, bounce-hub, counterfactual and equity logic shared by both backends |
| `queries.py` | ISO GQL (`-{2,4}->` correlated on `case_chain_id`; `-{2,3}->` uncorrelated for prospective routing) and SQL |
| `backend.py` | `BigQueryBackend` (GQL over `ReferralGraph`, `ST_DISTANCE`) and `LocalBackend` (pandas mirror of the parquet files, for offline development) |
| `mcp.py` | Google-managed BigQuery MCP server via `McpToolset` + read-only / no-`audit_*` guards |
| `sql/create_graph.sql` | Property graph DDL |
| `../tests/test_agent_offline.py` | Offline checks: counts, hard constraints, audit-column isolation, route guard |

**Change from §2:** ADK lets an agent have only one parent. So the "full brief" is put together by the root, which calls the specialists in order as `AgentTool`s. There is no separate `SequentialAgent`. State still flows through each specialist's `output_key` (`child_profile`, `recommended_route`, ...).

Offline results (NY): 44 chains traced, 26 breaches. Coordinator 012 is the top upstream bounce hub: 7 breaches, 194 child-days over 45, internal wait 6 days, waitlist rank 10/30. A pre-checked e-referral at 012 avoids 5 breaches and saves 154 delayed child-days. The flat-sort decoy 025 (waitlist 80) avoids 0. Bronx tract 36005019700 (Spanish, Medicaid, no car) gets 001 → 009 → 017 → 028, about 38 days, with the eval hub 0.8 km away.

### Run

```bash
# offline (no GCP): agent/.env -> A4I_BACKEND=local, GOOGLE_API_KEY=...
.venv312/bin/python tests/test_agent_offline.py
.venv312/bin/adk web            # from repo root, pick "agent"

# BigQuery Graph: A4I_BACKEND=bigquery, GOOGLE_CLOUD_PROJECT=..., GOOGLE_GENAI_USE_VERTEXAI=TRUE,
# GOOGLE_CLOUD_LOCATION=us-central1, A4I_BQ_MCP_ENABLED=true
bash scripts/load.sh NY && bq query --use_legacy_sql=false < agent/sql/create_graph.sql
adk deploy cloud_run --project $GOOGLE_CLOUD_PROJECT --region us-central1 --service_name first-milestones --with_ui ./agent
```

---

## 6. Fixes on top of the first version (milan-agent-dev)

From the "Coca" test run:

| Problem seen | Fix |
|---|---|
| Caregiver note mentioned a "sliding scale" | Rule in every prompt, plus an `after_model_callback` on `family_comms` that replaces any sliding-scale / co-pay sentence (EN + ES): Part C evaluation, the IFSP and service coordination are free to every family |
| Transport flags explained inconsistently | `find_compliant_pathways` returns `transport` with both distances and their meaning: eval hub km = the family's one trip; therapy vendor km = staff travel, therapy at home |
| No warning about a high-breach coordinator | `warnings` names the coordinator's past breaches ("6 of its 11 past chains, 6 after paper fax") when the rate is 50% or more |
| Day estimates read as promises | `estimate_basis` on the recommended route; prompts say "historical averages, not a promise" |
| Rejection counts did not add up | `candidates_evaluated = compliant_count + rejected_count`; `rejection_how_to_read` explains routes rejected for more than one reason |
| Agent picked a clinic silently | With no referring clinic, intake and router use the nearest clinic and say so (`clinic_auto_selected`) |
| Symptoms did not match the concern area | `check_referral_packet(symptoms=...)` flags the mismatch |
| Guessed pronoun | `child_name` in the profile; every prompt: name or "the child", they/them |
| Disclaimer repeated in every answer | `HONESTY_RULES` replaced by working rules; only the root says once that providers are synthetic; tools no longer return the note |

From the code review:

| Problem | Fix |
|---|---|
| BigQuery queries were not filtered to the state (the dataset can hold six) | Every SQL and GQL statement filters `state_code = A4I_STATE` (validated 2-letter code) |
| Network auditor could `SELECT *` the ACS table through MCP and see `audit_*` | Table allowlist in `readonly_no_audit_guard`; MCP write tools hidden with `tool_filter` |
| The ADK dev UI does not draw Mermaid | `render_pathway_diagram` also returns `hop_table_markdown` |
| A failed routing call could leave an earlier child's routes "verified" | State is cleared at the start of each routing call |
| Judges cannot see the graph query | `trace_breached_chains` and `find_compliant_pathways` return `graph_query` |

Tests: `tests/test_fixes_offline.py` (14 tests) next to `tests/test_agent_offline.py`.
