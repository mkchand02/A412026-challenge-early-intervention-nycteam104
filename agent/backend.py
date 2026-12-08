"""Data access: BigQuery Graph (production) or local parquet (offline development).

Both backends return the same DataFrame shapes so routing.py never needs to know
which one is active. The BigQuery backend runs the variable-length traversals as
ISO GQL against a4i_early_intervention.ReferralGraph; the local backend mirrors
those semantics in pandas and is labelled as such in every tool response.
"""

from __future__ import annotations

import math
from collections import defaultdict
from functools import lru_cache

import pandas as pd

from . import config, queries

CLINIC = "Screening_Pediatric_Clinic"
COORDINATOR = "Part_C_Intake_Coordinator"
EVAL_HUB = "Multidisciplinary_Eval_Hub"
VENDOR = "EI_Therapy_Vendor"
BOUNCE_PREFIX = "Re-Referral"


class BaseBackend:
    name = "base"

    # ---- primitives each backend implements -------------------------------------
    def providers(self) -> pd.DataFrame: ...
    def handoffs(self) -> pd.DataFrame: ...
    def tracts(self, include_audit: bool = False) -> pd.DataFrame: ...
    def agencies(self) -> pd.DataFrame: ...
    def traced_chains(self, min_hops: int = 2, max_hops: int = 4) -> pd.DataFrame: ...
    def candidate_paths(self, max_hops: int = 3) -> pd.DataFrame: ...
    def distances_km(self, lat: float, lon: float) -> dict[str, float]: ...
    def tract_for_point(self, lat: float, lon: float) -> str | None: ...

    def nearest_tract(self, lat: float, lon: float) -> dict:
        """Nearest loaded tract by centroid (used when an address falls outside the extract)."""
        t = self.tracts()
        km = [_haversine_km(lat, lon, a, o) for a, o in zip(t["latitude"], t["longitude"])]
        i = min(range(len(km)), key=km.__getitem__)
        return {"census_tract_geoid": t["census_tract_geoid"].iloc[i], "km": km[i]}

    # ---- shared derived views ---------------------------------------------------
    @lru_cache(maxsize=1)
    def provider_index(self) -> pd.DataFrame:
        return self.providers().set_index("provider_id")

    @lru_cache(maxsize=1)
    def edge_stats(self) -> pd.DataFrame:
        """Per (source, target) statistics over non-bounce handoffs."""
        e = self.handoffs()
        e = e[~e["handoff_reason"].str.startswith(BOUNCE_PREFIX)]
        g = e.groupby(["source_provider_id", "target_provider_id"])
        out = g.agg(
            n=("handoff_wait_days", "size"),
            mean_days=("handoff_wait_days", "mean"),
            fax_share=("transmission_channel", lambda s: float((s == "paper_fax").mean())),
            dominant_channel=("transmission_channel", lambda s: s.value_counts().index[0]),
        ).reset_index()
        return out


def _clean_frame(df: pd.DataFrame) -> pd.DataFrame:
    df = df.drop(columns=[c for c in df.columns if c.endswith("_geom")], errors="ignore")
    for col in ("census_tract_geoid", "child_home_tract_geoid"):
        if col in df.columns:
            df[col] = df[col].astype(str).str.zfill(11)
    if "county_fips" in df.columns:
        df["county_fips"] = df["county_fips"].astype(str).str.zfill(5)
    return df.reset_index(drop=True)


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


class LocalBackend(BaseBackend):
    """Offline mirror over data/*.parquet. Not a substitute for the graph in the demo."""

    name = "local_parquet_offline (pandas mirror of the GQL traversal)"

    @lru_cache(maxsize=None)
    def _read(self, table: str) -> pd.DataFrame:
        df = pd.read_parquet(config.DATA_DIR / f"{table}.parquet")
        return _clean_frame(df[df["state_code"] == config.STATE].copy())

    def providers(self):
        return self._read("pediatric_and_ei_provider_directory")

    def handoffs(self):
        return self._read("deidentified_part_c_referral_logs")

    def tracts(self, include_audit=False):
        cols = queries.TRACT_ROUTING_COLUMNS + (queries.TRACT_AUDIT_COLUMNS if include_audit else [])
        return self._read("acs_under5_tract_demographics")[cols].copy()

    def agencies(self):
        return self._read("idea_part_c_agency_performance")

    @lru_cache(maxsize=8)
    def traced_chains(self, min_hops=2, max_hops=4):
        roles = self.provider_index()["node_role"]
        rows = []
        for cid, g in self.handoffs().sort_values(["case_chain_id", "hop_sequence"]).groupby("case_chain_id"):
            if g["hop_sequence"].iloc[0] != 1 or roles.get(g["source_provider_id"].iloc[0]) != CLINIC:
                continue
            # contiguity: each hop starts where the previous one ended
            if (g["source_provider_id"].iloc[1:].values != g["target_provider_id"].iloc[:-1].values).any():
                continue
            g = g.head(max_hops)
            if len(g) < min_hops:
                continue
            rows.append(
                dict(
                    case_chain_id=cid,
                    origin_id=g["source_provider_id"].iloc[0],
                    terminal_id=g["target_provider_id"].iloc[-1],
                    total_hops=len(g),
                    chain_wait_days=int(g["handoff_wait_days"].sum()),
                    fax_hops=int((g["transmission_channel"] == "paper_fax").sum()),
                    bounce_hops=int(g["handoff_reason"].str.startswith(BOUNCE_PREFIX).sum()),
                )
            )
        return pd.DataFrame(rows)

    @lru_cache(maxsize=4)
    def candidate_paths(self, max_hops=3):
        roles = self.provider_index()["node_role"]
        adj = defaultdict(list)
        for r in self.edge_stats().itertuples():
            adj[r.source_provider_id].append(r)
        rows = []

        def walk(path, edges):
            if 2 <= len(edges) <= max_hops and roles.get(path[-1]) == VENDOR:
                rows.append(
                    dict(
                        clinic_id=path[0],
                        coord_id=path[1],
                        hub_id=path[2] if len(edges) == 3 else None,
                        vendor_id=path[-1],
                        n_hops=len(edges),
                        est_days=sum(e.mean_days for e in edges),
                        observed_combinations=math.prod(e.n for e in edges),
                    )
                )
            if len(edges) >= max_hops:
                return
            for e in adj[path[-1]]:
                walk(path + [e.target_provider_id], edges + [e])

        for clinic in self.providers().query("node_role == @CLINIC")["provider_id"]:
            walk([clinic], [])
        return pd.DataFrame(rows)

    @lru_cache(maxsize=1)
    def _tract_geoms(self) -> list[tuple[str, bytes]]:
        df = pd.read_parquet(config.DATA_DIR / "acs_under5_tract_demographics.parquet",
                             columns=["state_code", "census_tract_geoid", "tract_geom"])
        df = df[df["state_code"] == config.STATE]
        return [(str(g).zfill(11), bytes(w)) for g, w in zip(df["census_tract_geoid"], df["tract_geom"])]

    def tract_for_point(self, lat, lon):
        from .geocode import point_in_wkb

        for geoid, wkb in self._tract_geoms():
            if point_in_wkb(lon, lat, wkb):
                return geoid
        return None

    def distances_km(self, lat, lon):
        p = self.providers()
        return {r.provider_id: _haversine_km(lat, lon, r.latitude, r.longitude) for r in p.itertuples()}


class BigQueryBackend(BaseBackend):
    name = "bigquery_graph (ISO GQL over a4i_early_intervention.ReferralGraph)"

    def __init__(self):
        from google.cloud import bigquery

        self._bq = bigquery
        self.client = bigquery.Client(project=config.PROJECT, location=config.LOCATION)

    def _df(self, sql: str, params: list | None = None) -> pd.DataFrame:
        job_config = self._bq.QueryJobConfig(query_parameters=params or [])
        rows = self.client.query(sql, job_config=job_config).result()
        return pd.DataFrame([dict(r.items()) for r in rows])

    @lru_cache(maxsize=1)
    def providers(self):
        return _clean_frame(self._df(queries.PROVIDERS_SQL))

    @lru_cache(maxsize=1)
    def handoffs(self):
        return _clean_frame(self._df(queries.HANDOFFS_SQL))

    @lru_cache(maxsize=2)
    def tracts(self, include_audit=False):
        return _clean_frame(self._df(queries.tracts_sql(include_audit)))

    @lru_cache(maxsize=1)
    def agencies(self):
        return self._df(queries.AGENCIES_SQL)

    @lru_cache(maxsize=8)
    def traced_chains(self, min_hops=2, max_hops=4):
        df = self._df(queries.traced_chains_gql(min_hops, max_hops))
        if df.empty:
            return df
        # keep the full episode, not its shorter prefixes
        df = df.sort_values("total_hops", ascending=False).drop_duplicates("case_chain_id")
        return df.reset_index(drop=True)

    @lru_cache(maxsize=4)
    def candidate_paths(self, max_hops=3):
        df = self._df(queries.candidate_paths_gql(max_hops))
        if not df.empty:
            df["hub_id"] = df["hub_id"].where(df["hub_id"].notna(), None)
        return df

    @lru_cache(maxsize=256)
    def tract_for_point(self, lat, lon):
        params = [
            self._bq.ScalarQueryParameter("lat", "FLOAT64", float(lat)),
            self._bq.ScalarQueryParameter("lon", "FLOAT64", float(lon)),
        ]
        df = self._df(queries.TRACT_FOR_POINT_SQL, params)
        return None if df.empty else str(df["census_tract_geoid"].iloc[0]).zfill(11)

    @lru_cache(maxsize=256)
    def distances_km(self, lat, lon):
        params = [
            self._bq.ScalarQueryParameter("lat", "FLOAT64", float(lat)),
            self._bq.ScalarQueryParameter("lon", "FLOAT64", float(lon)),
        ]
        df = self._df(queries.DISTANCES_SQL, params)
        return dict(zip(df["provider_id"], df["km"].astype(float)))


@lru_cache(maxsize=1)
def get_backend() -> BaseBackend:
    if config.BACKEND == "local":
        return LocalBackend()
    return BigQueryBackend()
