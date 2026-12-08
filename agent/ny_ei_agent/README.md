# ny_ei_agent: NY IDEA Part C 45-day triage agent

ADK agent for the A4I2026 early-intervention challenge, state **NY**, Tracks 1 and 2 combined.
It replaces the California sample-data engine in `agent/dds_triage_agent` and `agent/sample_data.py`.
Ankit's `static/` UI is kept to be wired to this agent next.

## Architecture

```
intake_coordinator (root)  tool: validate_data_traps
 ├─ AgentTool pathway_router       tool: find_compliant_pathways     (no SQL, no MCP, no audit_*)
 ├─ AgentTool network_auditor      tools: trace_breached_chains, trace_chain_path,
 │                                        rank_bounce_hubs, simulate_fix
 │                                        + BigQuery MCP (read-only, table allowlist)
 ├─ AgentTool equity_auditor       tool: equity_audit                (only reader of audit_*)
 └─ AgentTool family_communicator  no tools (EN + ES caregiver note)
```

| File | What it holds |
|---|---|
| `agent.py` | The 5 agents and their tools |
| `prompts.py` | Agent instructions |
| `tools.py` | ADK function tools; each writes a `brief_*` key into session state for the UI |
| `data.py` | GQL statements and the BigQuery / local-parquet backends |
| `analysis.py` | Shared logic: chain table, flat-vs-graph, counterfactual fix, routing, equity |
| `guards.py` | `before_tool_callback`s: MCP table allowlist + read-only; no race terms in routing requests |
| `mcp.py` | Google-managed BigQuery MCP server, token refreshed per request |
| `smoke.py` | Live BigQuery check of every query against expected NY numbers |

### Graph queries (ISO GQL on `a4i_early_intervention.ReferralGraph`)
- **Historical chains:** `-[hops:ReferralHandoff]->{2,4}` from a clinic to a therapy vendor, with every hop
  on one `case_chain_id` and the path starting at hop 1. The longest path per chain is kept, which
  drops the 3-hop prefixes of the 8 chains that end vendor → vendor (52 rows → 44 chains).
- **Uncorrelated count:** the same pattern without correlation, shown as the trap (14,740 paths).
- **New-child routing:** deliberately uncorrelated (it is planning, not history), anchored at the
  referring clinic, fixed to Clinic → Coordinator → Eval Hub → Vendor. Averaging, eligibility,
  bounce exclusion and distances are done in Python.
- **One chain's path:** `->{1,4}` with the chain id pinned on every hop.

## Run

```bash
pip install -r agent/ny_ei_agent/requirements.txt
cp agent/ny_ei_agent/.env.example agent/ny_ei_agent/.env   # then fill in the project
```

**Offline tests** (parquet files, no GCP needed):
```bash
cd agent && EI_BACKEND=local EI_USE_MCP=false python -m pytest tests -q
```

**Live check in Cloud Shell** (after `bash scripts/load.sh NY` and the Section 13 `CREATE PROPERTY GRAPH`):
```bash
cd agent && GOOGLE_CLOUD_PROJECT=<project> python -m ny_ei_agent.smoke
```

**Chat in the ADK dev UI:**
```bash
cd agent && adk web    # choose ny_ei_agent
```

**Deploy to Cloud Run:**
```bash
adk deploy cloud_run --project <project> --region us-central1 \
  --service_name ny-ei-triage --with_ui agent/ny_ei_agent
gcloud run services update ny-ei-triage --region us-central1 --min-instances=1
```
Service account roles: BigQuery Job User, BigQuery Data Viewer, Vertex AI User, MCP Tool User.

## Golden questions (answers must match `tests/test_ny_agent.py`)
1. "Did you check the data?" → LEP 89/89 zero; NSCH 6 strata, naive join 534; 44 / 35 / 26; 2 age-wrap chains.
2. "Trace the breached chains." → 26, all 4 hops, 67–77 days, 690 child-days over.
3. "Why does Coordinator 012 look healthy?" → wait 6 d, flat rank #10, 7 of 11 breached, 194 days over, all via fax to Hub 016.
4. "Route a 22-month-old, Spanish, Medicaid, no car, tract 36005019700, clinic SYN-PROV-NY-001." → 001 → 009 → 017 → 027, 35.8 d, hub 0.8 km.
5. "Which single fix saves the most?" → NY-012 electronic + pre-check: 7 → 0, statewide 26 → 19, 194 days; fax alone clears 0.
6. "Who bears the brunt?" → no poverty or zero-vehicle concentration; the gap is upstate distance.
7. "Same child but 31 months, clinic SYN-PROV-NY-007." → age-out risk; only compliant hub is 019 (~180 km) → tele or mobile evaluation.

## Not yet verified
- The GQL has only been checked offline. Run `smoke.py` on BigQuery first; it prints any failing query.
- The BigQuery MCP tool names are filtered by pattern (read-only), not by an exact list.
