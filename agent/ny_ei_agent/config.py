"""Settings for the NY IDEA Part C triage agent.

Everything can be overridden with environment variables (see .env.example).
"""

import os
from pathlib import Path

# Which state's rows to use. The official loader puts one state in the dataset,
# but the local parquet files hold all six, so we filter on this everywhere.
STATE = os.environ.get("EI_STATE", "NY")

# "bigquery" (default, what the demo and the judges see) or "local"
# (reads the repo's data/*.parquet with pandas; for offline development and tests only).
BACKEND = os.environ.get("EI_BACKEND", "bigquery").lower()

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT") or os.environ.get("EI_PROJECT")
DATASET = os.environ.get("EI_DATASET", "a4i_early_intervention")
GRAPH = f"{DATASET}.ReferralGraph"
BQ_LOCATION = os.environ.get("EI_BQ_LOCATION", "US")

MODEL = os.environ.get("EI_MODEL", "gemini-2.5-flash")

# Attach the Google-managed BigQuery MCP server to the network auditor.
USE_MCP = os.environ.get("EI_USE_MCP", "true").lower() in ("1", "true", "yes")
MCP_URL = os.environ.get("EI_MCP_URL", "https://bigquery.googleapis.com/mcp")

# Repo data folder, used only by the local backend.
DATA_DIR = Path(os.environ.get("EI_DATA_DIR", Path(__file__).resolve().parents[2] / "data"))

# Business rules (IDEA Part C).
MAX_DAYS = 45
AGE_OUT_MONTHS = 36
AGE_OUT_RISK_MONTHS = 30
TRANSITION_DUE_MONTHS = 33
ZERO_VEHICLE_TRACT_RATE = 0.40
HUB_TRAVEL_FLAG_KM = 15
NEVER_DEFAULT_IN_PERSON_KM = 60

# Expected NY sanity counts (from the official starter data). Used by validate_data_traps.
EXPECTED_CHAINS = 44
EXPECTED_CHAINS_3PLUS = 35
EXPECTED_BREACHED = 26
