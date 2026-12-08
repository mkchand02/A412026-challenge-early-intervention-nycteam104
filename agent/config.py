"""Runtime configuration for the First Milestones agent (read from env / agent/.env)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

AGENT_DIR = Path(__file__).resolve().parent
REPO_ROOT = AGENT_DIR.parent
load_dotenv(AGENT_DIR / ".env", override=False)


def _flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


# "bigquery" runs ISO GQL against a4i_early_intervention.ReferralGraph.
# "local" mirrors the same traversals in pandas over data/*.parquet (offline dev only).
BACKEND = os.getenv("A4I_BACKEND", "bigquery").strip().lower()
STATE = os.getenv("A4I_STATE", "NY").strip().upper()

PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT") or None
DATASET = os.getenv("A4I_DATASET", "a4i_early_intervention")
LOCATION = os.getenv("A4I_LOCATION", "US")
GRAPH = f"{DATASET}.ReferralGraph"
DATA_DIR = Path(os.getenv("A4I_DATA_DIR", str(REPO_ROOT / "data")))

MODEL = os.getenv("A4I_MODEL", "gemini-2.5-flash")

# Address -> tract GEOID lookup (Google Geocoding, Census fallback). When false, the
# resolve_home_tract tool is not given to any agent and no address leaves the system.
GEOCODING_ENABLED = _flag("A4I_GEOCODING_ENABLED", "true")

# Google-managed BigQuery MCP server (remote, streamable HTTP).
BQ_MCP_ENABLED = _flag("A4I_BQ_MCP_ENABLED")
BQ_MCP_URL = os.getenv("A4I_BQ_MCP_URL", "https://bigquery.googleapis.com/mcp")

# Address-to-tract resolution (Google Maps / US Census Geocoder).
GEOCODING_ENABLED = _flag("A4I_GEOCODING_ENABLED", "true")

# Policy constants.
CLOCK_DAYS = 45  # IDEA Part C: referral -> evaluation -> initial IFSP (34 CFR 303.310)
PART_C_AGE_LIMIT_MONTHS = 36
AGING_OUT_WARNING_MONTHS = 33
TRANSPORT_NO_VEHICLE_RATE = 0.30  # tract share of zero-vehicle households that triggers the guardrail
TRANSPORT_MAX_KM = 15.0  # eval-hub distance considered a barrier for a family without a car
DAYS_PER_MONTH = 30.44
