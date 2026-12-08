# First Milestones agent (New York)

An ADK triage and network-audit agent for IDEA Part C coordinators. It finds a <=45-day referral pathway for a new child, exposes the multi-hop bounce hubs breaking the 45-day clock, runs a post-output Equity Audit, and writes an English + Spanish caregiver note. Design and architecture: [`DESIGN.md`](DESIGN.md).

All providers (`SYN-PROV-*`), agencies (`SYN-PARTC-*`) and referral chains are **100% synthetic**. Census tract data is real ACS data. NSCH data is statewide only.

## Running the agent with `adk web`

### 1. Install dependencies

From the repo root:

```bash
python3.12 -m venv .venv312
.venv312/bin/pip install -r agent/requirements.txt
```

### 2. Create `agent/.env`

This file is git-ignored, so every teammate creates their own. Pick one mode.

**Offline mode** (local `data/*.parquet` + Gemini API key, no Google Cloud needed):

```bash
A4I_BACKEND=local
A4I_STATE=NY
A4I_MODEL=gemini-2.5-flash
GOOGLE_GENAI_USE_VERTEXAI=FALSE
GOOGLE_API_KEY=<key from https://aistudio.google.com/apikey>
```

**BigQuery Graph mode** (the real backend; use this for the demo video):

```bash
A4I_BACKEND=bigquery
A4I_STATE=NY
A4I_DATASET=a4i_early_intervention
A4I_LOCATION=US
A4I_MODEL=gemini-2.5-flash
GOOGLE_GENAI_USE_VERTEXAI=TRUE
GOOGLE_CLOUD_PROJECT=<your-project-id>
GOOGLE_CLOUD_LOCATION=us-central1
A4I_BQ_MCP_ENABLED=true
```

**Optional, either mode: address to tract lookup.** Add a Google Maps key so coordinators can type an address or place name instead of an 11-digit GEOID:

```bash
GOOGLE_MAPS_API_KEY=<key with the Geocoding API enabled>
```

Without it, the agent falls back to the free US Census Geocoder, which only accepts full street addresses. Addresses outside the 89 loaded NY tracts are flagged, with the nearest loaded tract suggested for the coordinator to confirm. The address itself is never stored. Use synthetic or landmark addresses in demos.

To turn address lookup off completely, so no address is ever sent to an outside service:

```bash
A4I_GEOCODING_ENABLED=false
```

The `resolve_home_tract` tool is then removed from `intake_agent`, and the agent asks the coordinator for the 11-digit tract GEOID instead.

BigQuery mode needs this one-time setup first:

```bash
gcloud auth application-default login
gcloud config set project <your-project-id>
bash scripts/load.sh NY                                              # loads tables + a4i-graph reservation
bq query --use_legacy_sql=false < agent/sql/create_graph.sql         # creates ReferralGraph
```

Wait about 60 seconds after the reservation is created before the first graph query.

### 3. Start the web UI

**Custom First Milestones UI** (chat interface with Recommended Pathway appended to the page):

```bash
.venv312/bin/uvicorn web.server:app --reload --port 8080
```

Open http://127.0.0.1:8080.

**ADK developer UI (`adk web`)** — run from the **repo root**, not from inside `agent/`:

```bash
.venv312/bin/adk web --port 8000 .
```

Open http://127.0.0.1:8000 and pick **agent** in the app dropdown (top left).

**In Cloud Shell**, allow the Web Preview origin:

```bash
adk web --host 0.0.0.0 --port 8000 --allow_origins "regex:https://.*\.cloudshell\.dev" .
```

then use **Web Preview → Preview on port 8000**.

Restart the server after any change to `agent/.env`.

### 4. Try it

- *"Full brief: 22-month-old, speech delay, Spanish at home, Medicaid, no car, tract 36005019700."*
- *"Route a 26-month-old, autism screen, Spanish at home, Medicaid, family lives at <street address, Bronx>."*
- *"Where are cases bouncing in our state?"*
- *"Why does Coordinator 012 look healthy in a spreadsheet but show up in breached cases?"*
- *"If we fix one intake hub, which saves the most delayed child-days?"*
- *"Which neighborhoods bear the brunt of >45-day breaches?"*
- *"Why didn't you use limited_english_rate?"*

The **Events** tab shows which specialist and tool ran, which is how you confirm the graph tools were called.

## Testing without the model

```bash
.venv312/bin/python tests/test_agent_offline.py
```

Checks the traced chain counts (44 chains, 26 breaches), the hard routing constraints, that `audit_*` columns never reach routing, and the route guardrail.

## Deploying to Cloud Run

**Custom First Milestones web UI** (recommended — uses `Dockerfile` and serves `web.server:app`):

```bash
bash scripts/deploy_cloud_run.sh
```

**ADK developer UI (`adk web`)**:

```bash
adk deploy cloud_run --project <your-project-id> --region us-central1 \
  --service_name first-milestones --with_ui ./agent
```

Grant the service account `roles/bigquery.user`, `roles/bigquery.dataViewer`, `roles/aiplatform.user` and `roles/mcp.toolUser`. If the MCP connection fails, set `A4I_BQ_MCP_ENABLED=false`. The custom graph tools do not depend on it.

## Files

| File | Purpose |
|---|---|
| `agent.py` | `root_agent`, which calls the five specialists through `AgentTool` |
| `subagents.py` | Specialists and the route-verification guardrail |
| `tools.py` | ADK function tools |
| `routing.py` | Routing, bounce-hub, counterfactual and equity logic |
| `queries.py` | ISO GQL and SQL |
| `backend.py` | BigQuery Graph backend and offline parquet backend |
| `geocode.py` | Address to tract GEOID: Google Geocoding + point-in-tract, Census Geocoder fallback |
| `mcp.py` | Google-managed BigQuery MCP toolset + read-only guards |
| `sql/create_graph.sql` | Property graph DDL |
