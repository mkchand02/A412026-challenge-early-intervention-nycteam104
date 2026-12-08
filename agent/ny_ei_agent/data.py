"""Data access for the NY triage agent.

Two backends with the same interface:

* BigQueryData: the real one. Runs ISO GQL over `a4i_early_intervention.ReferralGraph`
  (variable-length -{2,4}-> traversals, case_chain_id correlated) plus plain SQL lookups.
* LocalData: reads the repo's data/*.parquet with pandas and reproduces the same results.
  For offline development, the front-end lane, and the golden tests. Never demo on it.

Both return pandas DataFrames, so the analysis code in analysis.py is shared.

Privacy rule enforced here: `route_tract()` never returns audit_* columns. Only
`equity_tracts()` does, and only the equity tool calls it.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

import pandas as pd

from . import config

AUDIT_COLS = [
    "audit_black_share",
    "audit_hispanic_share",
    "audit_asian_share",
    "audit_indigenous_share",
    "audit_white_share",
]
ROUTE_TRACT_COLS = [
    "census_tract_geoid",
    "county_name",
    "children_under_5_count",
    "poverty_rate",
    "no_vehicle_rate",
    "latitude",
    "longitude",
]
PROVIDER_COLS = [
    "provider_id",
    "state_code",
    "county_name",
    "synthetic_organization_name",
    "node_role",
    "part_c_vendor_enrolled",
    "accepts_medicaid",
    "bilingual_services_listed",
    "monthly_slot_capacity",
    "active_waitlist_count",
    "median_internal_wait_days",
    "latitude",
    "longitude",
]
HOP_COLS = [
    "referral_event_id",
    "case_chain_id",
    "hop_sequence",
    "child_home_tract_geoid",
    "child_age_months",
    "concern_domain",
    "source_provider_id",
    "target_provider_id",
    "handoff_reason",
    "transmission_channel",
    "handoff_wait_days",
    "dropoff_rate_pct",
    "referral_date",
]

# Inputs that get inlined into GQL are validated against these patterns first.
_PROVIDER_RE = re.compile(r"^SYN-PROV-[A-Z]{2}-\d{3}$")
_CHAIN_RE = re.compile(r"^CHAIN-[A-Z]{2}-\d{3}$")
_TRACT_RE = re.compile(r"^\d{11}$")
_STATE_RE = re.compile(r"^[A-Z]{2}$")


def valid_provider_id(v: str) -> str:
    v = (v or "").strip().upper()
    if not _PROVIDER_RE.match(v):
        raise ValueError(f"Not a provider id like SYN-PROV-{config.STATE}-001: {v!r}")
    return v


def valid_chain_id(v: str) -> str:
    v = (v or "").strip().upper()
    if not _CHAIN_RE.match(v):
        raise ValueError(f"Not a chain id like CHAIN-{config.STATE}-004: {v!r}")
    return v


def valid_tract(v: str) -> str:
    v = (v or "").strip()
    if not _TRACT_RE.match(v):
        raise ValueError(f"A census tract GEOID has 11 digits, e.g. 36005019700: {v!r}")
    return v


# ---------------------------------------------------------------------------
# GQL statements (BigQuery ISO GQL, see notebook Section 13 rules)
# ---------------------------------------------------------------------------

def gql_correlated_paths(graph: str, state: str) -> str:
    """Every historical referral chain, one child per path.

    Correlation: all hops share one case_chain_id AND the path starts at hop 1.
    A 4-hop chain whose 3-hop prefix also ends at a therapy vendor matches twice,
    so callers keep the longest path per chain (analysis.dedupe_paths).
    """
    return f"""
GRAPH {graph}
MATCH (clinic:CareNode {{node_role: 'Screening_Pediatric_Clinic'}})
      -[hops:ReferralHandoff]->{{2,4}}
      (vendor:CareNode {{node_role: 'EI_Therapy_Vendor'}})
WHERE clinic.state_code = '{state}'
  AND (SELECT COUNT(DISTINCT h.case_chain_id) FROM UNNEST(hops) AS h) = 1
  AND hops[OFFSET(0)].hop_sequence = 1
LET chain_id = hops[OFFSET(0)].case_chain_id,
    n_hops = ARRAY_LENGTH(hops),
    chain_days = (SELECT SUM(h.handoff_wait_days) FROM UNNEST(hops) AS h),
    fax_hops = (SELECT COUNTIF(h.transmission_channel = 'paper_fax') FROM UNNEST(hops) AS h)
FILTER n_hops >= 2
RETURN chain_id, n_hops, chain_days, fax_hops,
       clinic.provider_id AS clinic_id, vendor.provider_id AS vendor_id
""".strip()


def gql_uncorrelated_count(graph: str, state: str) -> str:
    """The trap: the same pattern without case_chain_id correlation stitches children together."""
    return f"""
GRAPH {graph}
MATCH (clinic:CareNode {{node_role: 'Screening_Pediatric_Clinic'}})
      -[hops:ReferralHandoff]->{{2,4}}
      (vendor:CareNode {{node_role: 'EI_Therapy_Vendor'}})
WHERE clinic.state_code = '{state}'
RETURN COUNT(*) AS uncorrelated_paths
""".strip()


def gql_route_candidates(graph: str, clinic_id: str) -> str:
    """Prospective routing for a NEW child: deliberately not correlated on case_chain_id.

    Anchored at the referring clinic and fixed to Clinic -> Coordinator -> Eval Hub -> Vendor,
    so the uncorrelated search stays small. One row per historical edge combination;
    analysis.py averages them per node sequence and applies the eligibility rules.
    """
    return f"""
GRAPH {graph}
MATCH (clinic:CareNode {{provider_id: '{clinic_id}'}})
      -[e1:ReferralHandoff]->(coord:CareNode {{node_role: 'Part_C_Intake_Coordinator'}})
      -[e2:ReferralHandoff]->(hub:CareNode {{node_role: 'Multidisciplinary_Eval_Hub'}})
      -[e3:ReferralHandoff]->(vendor:CareNode {{node_role: 'EI_Therapy_Vendor'}})
RETURN coord.provider_id AS coord_id, hub.provider_id AS hub_id, vendor.provider_id AS vendor_id,
       e1.referral_event_id AS e1_id, e1.handoff_wait_days AS d1, e1.transmission_channel AS c1, e1.handoff_reason AS r1,
       e2.referral_event_id AS e2_id, e2.handoff_wait_days AS d2, e2.transmission_channel AS c2, e2.handoff_reason AS r2,
       e3.referral_event_id AS e3_id, e3.handoff_wait_days AS d3, e3.transmission_channel AS c3, e3.handoff_reason AS r3
""".strip()


def gql_chain_path(graph: str, chain_id: str) -> str:
    """One child's path, found by graph traversal with the chain id pinned on every hop."""
    return f"""
GRAPH {graph}
MATCH (src:CareNode)-[hops:ReferralHandoff]->{{1,4}}(dst:CareNode)
WHERE (SELECT LOGICAL_AND(h.case_chain_id = '{chain_id}') FROM UNNEST(hops) AS h)
  AND hops[OFFSET(0)].hop_sequence = 1
LET n_hops = ARRAY_LENGTH(hops),
    chain_days = (SELECT SUM(h.handoff_wait_days) FROM UNNEST(hops) AS h)
RETURN n_hops, chain_days, src.provider_id AS src_id, dst.provider_id AS dst_id
ORDER BY n_hops DESC
LIMIT 1
""".strip()


# ---------------------------------------------------------------------------
# Backends
# ---------------------------------------------------------------------------

class BigQueryData:
    name = "bigquery"

    def __init__(self) -> None:
        from google.cloud import bigquery  # imported lazily so the local backend needs no GCP libs

        self._bq = bigquery
        self.client = bigquery.Client(project=config.PROJECT, location=config.BQ_LOCATION)
        self.ds = f"{self.client.project}.{config.DATASET}"
        self.graph = config.GRAPH
        self.state = config.STATE
        if not _STATE_RE.match(self.state):
            raise ValueError("EI_STATE must be a two-letter code")
        self.executed: list[dict[str, str]] = []

    # -- helpers -------------------------------------------------------------
    def _run(self, sql: str, kind: str, **params: Any) -> pd.DataFrame:
        bq = self._bq
        qp = []
        for k, v in params.items():
            if isinstance(v, bool):
                qp.append(bq.ScalarQueryParameter(k, "BOOL", v))
            elif isinstance(v, int):
                qp.append(bq.ScalarQueryParameter(k, "INT64", v))
            elif isinstance(v, float):
                qp.append(bq.ScalarQueryParameter(k, "FLOAT64", v))
            else:
                qp.append(bq.ScalarQueryParameter(k, "STRING", v))
        job = self.client.query(sql, job_config=bq.QueryJobConfig(query_parameters=qp))
        df = job.result().to_dataframe(create_bqstorage_client=False)
        self.executed.append({"kind": kind, "query": sql, "job_id": job.job_id or ""})
        self.executed = self.executed[-20:]
        return df

    # -- tables (SQL) --------------------------------------------------------
    @lru_cache(maxsize=1)
    def providers(self) -> pd.DataFrame:
        cols = ", ".join(PROVIDER_COLS)
        return self._run(
            f"SELECT {cols} FROM `{self.ds}.pediatric_and_ei_provider_directory` WHERE state_code = @state",
            "sql",
            state=self.state,
        )

    @lru_cache(maxsize=1)
    def hops(self) -> pd.DataFrame:
        cols = ", ".join(HOP_COLS)
        df = self._run(
            f"SELECT {cols} FROM `{self.ds}.deidentified_part_c_referral_logs` WHERE state_code = @state",
            "sql",
            state=self.state,
        )
        return df.sort_values(["case_chain_id", "hop_sequence"]).reset_index(drop=True)

    def route_tract(self, geoid: str) -> dict | None:
        cols = ", ".join(ROUTE_TRACT_COLS)  # never audit_*
        df = self._run(
            f"SELECT {cols} FROM `{self.ds}.acs_under5_tract_demographics` WHERE census_tract_geoid = @geoid",
            "sql",
            geoid=valid_tract(geoid),
        )
        return None if df.empty else df.iloc[0].to_dict()

    @lru_cache(maxsize=1)
    def equity_tracts(self) -> pd.DataFrame:
        cols = ", ".join(ROUTE_TRACT_COLS + AUDIT_COLS)
        return self._run(
            f"SELECT {cols} FROM `{self.ds}.acs_under5_tract_demographics` WHERE state_code = @state",
            "sql",
            state=self.state,
        )

    @lru_cache(maxsize=1)
    def nsch(self) -> pd.DataFrame:
        return self._run(
            "SELECT survey_stratum_id, household_income_fpl_band, primary_home_language, "
            "standardized_screening_rate_pct, geographic_level "
            f"FROM `{self.ds}.nsch_developmental_screening_survey` WHERE state_code = @state "
            "ORDER BY survey_stratum_id",
            "sql",
            state=self.state,
        )

    @lru_cache(maxsize=1)
    def trap_counts(self) -> dict:
        ds = self.ds
        df = self._run(
            f"""
SELECT
  (SELECT COUNT(*) FROM `{ds}.acs_under5_tract_demographics` WHERE state_code = @state) AS tracts,
  (SELECT COUNTIF(limited_english_rate = 0) FROM `{ds}.acs_under5_tract_demographics` WHERE state_code = @state) AS lep_zero_tracts,
  (SELECT COUNT(*) FROM `{ds}.nsch_developmental_screening_survey` WHERE state_code = @state) AS nsch_rows,
  (SELECT COUNT(*) FROM `{ds}.acs_under5_tract_demographics` a
     JOIN `{ds}.nsch_developmental_screening_survey` n USING (state_code)
     WHERE a.state_code = @state) AS naive_join_rows,
  (SELECT COUNTIF(NOT STARTS_WITH(provider_id, 'SYN-PROV-'))
     FROM `{ds}.pediatric_and_ei_provider_directory` WHERE state_code = @state) AS non_synthetic_nodes
""",
            "sql",
            state=self.state,
        )
        return {k: int(v) for k, v in df.iloc[0].to_dict().items()}

    # -- graph (GQL) ---------------------------------------------------------
    @lru_cache(maxsize=1)
    def correlated_paths(self) -> pd.DataFrame:
        return self._run(gql_correlated_paths(self.graph, self.state), "gql")

    @lru_cache(maxsize=1)
    def uncorrelated_path_count(self) -> int:
        df = self._run(gql_uncorrelated_count(self.graph, self.state), "gql")
        return int(df.iloc[0, 0])

    @lru_cache(maxsize=16)
    def route_candidates(self, clinic_id: str) -> pd.DataFrame:
        return self._run(gql_route_candidates(self.graph, valid_provider_id(clinic_id)), "gql")

    def chain_path(self, chain_id: str) -> dict | None:
        df = self._run(gql_chain_path(self.graph, valid_chain_id(chain_id)), "gql")
        return None if df.empty else df.iloc[0].to_dict()

    def last_queries(self, kind: str = "gql", n: int = 1) -> list[str]:
        return [q["query"] for q in self.executed if q["kind"] == kind][-n:]


class LocalData:
    """Pandas mirror of BigQueryData over the repo's parquet files (offline use only)."""

    name = "local"

    def __init__(self) -> None:
        self.state = config.STATE
        self.dir = config.DATA_DIR
        self.executed: list[dict[str, str]] = []

    def _read(self, name: str) -> pd.DataFrame:
        df = pd.read_parquet(self.dir / f"{name}.parquet")
        return df[df["state_code"] == self.state].copy()

    @lru_cache(maxsize=1)
    def providers(self) -> pd.DataFrame:
        return self._read("pediatric_and_ei_provider_directory")[PROVIDER_COLS].reset_index(drop=True)

    @lru_cache(maxsize=1)
    def hops(self) -> pd.DataFrame:
        df = self._read("deidentified_part_c_referral_logs")[HOP_COLS]
        return df.sort_values(["case_chain_id", "hop_sequence"]).reset_index(drop=True)

    @lru_cache(maxsize=1)
    def _tracts(self) -> pd.DataFrame:
        return self._read("acs_under5_tract_demographics")

    def route_tract(self, geoid: str) -> dict | None:
        t = self._tracts()
        df = t[t["census_tract_geoid"] == valid_tract(geoid)][ROUTE_TRACT_COLS]  # never audit_*
        return None if df.empty else df.iloc[0].to_dict()

    def equity_tracts(self) -> pd.DataFrame:
        return self._tracts()[ROUTE_TRACT_COLS + AUDIT_COLS].reset_index(drop=True)

    @lru_cache(maxsize=1)
    def nsch(self) -> pd.DataFrame:
        df = self._read("nsch_developmental_screening_survey")
        return df[
            [
                "survey_stratum_id",
                "household_income_fpl_band",
                "primary_home_language",
                "standardized_screening_rate_pct",
                "geographic_level",
            ]
        ].sort_values("survey_stratum_id").reset_index(drop=True)

    @lru_cache(maxsize=1)
    def trap_counts(self) -> dict:
        t = self._tracts()
        n = self.nsch()
        p = self.providers()
        return {
            "tracts": len(t),
            "lep_zero_tracts": int((t["limited_english_rate"] == 0).sum()),
            "nsch_rows": len(n),
            "naive_join_rows": len(t) * len(n),  # what JOIN ... USING (state_code) produces
            "non_synthetic_nodes": int((~p["provider_id"].str.startswith("SYN-PROV-")).sum()),
        }

    @lru_cache(maxsize=1)
    def correlated_paths(self) -> pd.DataFrame:
        """Same rows the correlated GQL returns: every 2-4 hop prefix of a chain, starting
        at hop 1 from a clinic and ending at a therapy vendor."""
        roles = self.providers().set_index("provider_id")["node_role"]
        rows = []
        for cid, g in self.hops().groupby("case_chain_id"):
            g = g.sort_values("hop_sequence")
            if g.iloc[0]["hop_sequence"] != 1:
                continue
            clinic = g.iloc[0]["source_provider_id"]
            if roles.get(clinic) != "Screening_Pediatric_Clinic":
                continue
            for k in range(2, min(4, len(g)) + 1):
                sub = g.iloc[:k]
                end = sub.iloc[-1]["target_provider_id"]
                if roles.get(end) != "EI_Therapy_Vendor":
                    continue
                rows.append(
                    {
                        "chain_id": cid,
                        "n_hops": k,
                        "chain_days": int(sub["handoff_wait_days"].sum()),
                        "fax_hops": int((sub["transmission_channel"] == "paper_fax").sum()),
                        "clinic_id": clinic,
                        "vendor_id": end,
                    }
                )
        return pd.DataFrame(rows)

    @lru_cache(maxsize=1)
    def uncorrelated_path_count(self) -> int:
        """Count of 2-4 hop edge sequences clinic -> ... -> vendor ignoring case_chain_id."""
        h = self.hops()
        roles = self.providers().set_index("provider_id")["node_role"]
        out_edges: dict[str, list[str]] = {}
        for r in h.itertuples():
            out_edges.setdefault(r.source_provider_id, []).append(r.target_provider_id)

        def walk(node: str, depth: int) -> int:
            total = 0
            for nxt in out_edges.get(node, []):
                d = depth + 1
                if d >= 2 and roles.get(nxt) == "EI_Therapy_Vendor":
                    total += 1
                if d < 4:
                    total += walk(nxt, d)
            return total

        clinics = roles[roles == "Screening_Pediatric_Clinic"].index
        return sum(walk(c, 0) for c in clinics)

    @lru_cache(maxsize=16)
    def route_candidates(self, clinic_id: str) -> pd.DataFrame:
        clinic_id = valid_provider_id(clinic_id)
        h = self.hops()
        roles = self.providers().set_index("provider_id")["node_role"]
        e = h.assign(role_t=h["target_provider_id"].map(roles))
        e1 = e[(e.source_provider_id == clinic_id) & (e.role_t == "Part_C_Intake_Coordinator")]
        e2 = e[e.role_t == "Multidisciplinary_Eval_Hub"]
        e3 = e[e.role_t == "EI_Therapy_Vendor"]
        cols = ["referral_event_id", "source_provider_id", "target_provider_id",
                "handoff_wait_days", "transmission_channel", "handoff_reason"]

        def ren(df: pd.DataFrame, i: int) -> pd.DataFrame:
            return df[cols].rename(columns={
                "referral_event_id": f"e{i}_id", "source_provider_id": f"s{i}",
                "target_provider_id": f"t{i}", "handoff_wait_days": f"d{i}",
                "transmission_channel": f"c{i}", "handoff_reason": f"r{i}"})

        m = ren(e1, 1).merge(ren(e2, 2), left_on="t1", right_on="s2")
        m = m.merge(ren(e3, 3), left_on="t2", right_on="s3")
        m = m[m["s3"].map(roles) == "Multidisciplinary_Eval_Hub"]
        m = m.rename(columns={"t1": "coord_id", "t2": "hub_id", "t3": "vendor_id"})
        keep = ["coord_id", "hub_id", "vendor_id"] + [
            f"{p}{i}" for i in (1, 2, 3) for p in ("e", "d", "c", "r") if p != "e"
        ] + ["e1_id", "e2_id", "e3_id"]
        return m[keep].reset_index(drop=True)

    def chain_path(self, chain_id: str) -> dict | None:
        cid = valid_chain_id(chain_id)
        g = self.hops()
        g = g[g.case_chain_id == cid]
        if g.empty:
            return None
        return {
            "n_hops": len(g),
            "chain_days": int(g["handoff_wait_days"].sum()),
            "src_id": g.iloc[0]["source_provider_id"],
            "dst_id": g.iloc[-1]["target_provider_id"],
        }

    def last_queries(self, kind: str = "gql", n: int = 1) -> list[str]:
        return []


@lru_cache(maxsize=1)
def get_data():
    if config.BACKEND == "local":
        return LocalData()
    return BigQueryData()
