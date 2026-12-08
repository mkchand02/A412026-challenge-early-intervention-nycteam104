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
    def provider_languages(self) -> pd.DataFrame: ...
    def add_provider_language(
        self,
        provider_id: str,
        language: str,
        proficiency_level: str = "Bilingual Certified Staff",
        service_scope: str = "Direct Clinical Services",
        accepts_referrals: bool = True,
        notes: str = "",
    ) -> dict: ...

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
    def provider_languages_index(self) -> dict[str, set[str]]:
        """Mapping of provider_id -> set of normalized lowercase supported languages."""
        df = self.provider_languages()
        if df is None or df.empty:
            return {}
        out: dict[str, set[str]] = defaultdict(set)
        for _, r in df.iterrows():
            if bool(r.get("accepts_referrals", True)):
                lang = str(r["language"]).strip().lower()
                out[str(r["provider_id"])].add(lang)
        return dict(out)

    def supported_languages_for_provider(self, provider_id: str) -> list[str]:
        """Return sorted list of supported languages (capitalized) for a provider."""
        idx = self.provider_languages_index()
        langs = idx.get(provider_id, {"english"})
        return sorted({l.title() for l in langs})

    def providers_for_language(self, language: str) -> set[str]:
        """Return set of provider_ids that support the given language."""
        lang = (language or "").strip().lower()
        if not lang or lang in ("english", "en", "eng"):
            return set(self.provider_index().index)
        idx = self.provider_languages_index()
        return {pid for pid, langs in idx.items() if lang in langs}

    def clear_language_cache(self):
        try:
            self._read.cache_clear()
        except AttributeError:
            pass
        try:
            self.provider_languages.cache_clear()
        except AttributeError:
            pass
        try:
            self.provider_languages_index.cache_clear()
        except AttributeError:
            pass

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

    @lru_cache(maxsize=1)
    def provider_languages(self) -> pd.DataFrame:
        try:
            return self._read("provider_language_capabilities")
        except Exception:
            p = self.providers()
            rows = []
            for _, r in p.iterrows():
                rows.append({
                    "provider_id": r["provider_id"],
                    "state_code": config.STATE,
                    "language": "English",
                    "proficiency_level": "Native/Fluent",
                    "service_scope": "Direct Clinical Services",
                    "accepts_referrals": True,
                    "notes": "Standard",
                })
                if r.get("bilingual_services_listed"):
                    rows.append({
                        "provider_id": r["provider_id"],
                        "state_code": config.STATE,
                        "language": "Spanish",
                        "proficiency_level": "Bilingual Certified Staff",
                        "service_scope": "Direct Clinical Services",
                        "accepts_referrals": True,
                        "notes": "Bilingual staff",
                    })
            return pd.DataFrame(rows)

    def add_provider_language(
        self,
        provider_id: str,
        language: str,
        proficiency_level: str = "Bilingual Certified Staff",
        service_scope: str = "Direct Clinical Services",
        accepts_referrals: bool = True,
        notes: str = "",
    ) -> dict:
        lang_norm = str(language).strip().title()
        path = config.DATA_DIR / "provider_language_capabilities.parquet"
        if path.exists():
            df = pd.read_parquet(path)
        else:
            df = self.provider_languages().copy()

        mask = (df["provider_id"] == provider_id) & (df["language"].str.lower() == lang_norm.lower())
        if mask.any():
            df.loc[mask, "proficiency_level"] = proficiency_level
            df.loc[mask, "service_scope"] = service_scope
            df.loc[mask, "accepts_referrals"] = accepts_referrals
            df.loc[mask, "notes"] = notes
            action = "updated"
        else:
            st = str(self.provider_index().at[provider_id, "state_code"]) if provider_id in self.provider_index().index else config.STATE
            new_row = {
                "provider_id": provider_id,
                "state_code": st,
                "language": lang_norm,
                "proficiency_level": proficiency_level,
                "service_scope": service_scope,
                "accepts_referrals": accepts_referrals,
                "notes": notes,
            }
            df = pd.concat([df, pd.DataFrame([new_row])], ignore_index=True)
            action = "inserted"

        df.to_parquet(path, index=False)
        self.clear_language_cache()
        return {
            "status": "success",
            "action": action,
            "provider_id": provider_id,
            "language": lang_norm,
            "proficiency_level": proficiency_level,
            "service_scope": service_scope,
            "accepts_referrals": accepts_referrals,
        }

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
    def provider_languages(self):
        try:
            df = self._clean_frame(self._df(queries.PROVIDER_LANGUAGES_SQL))
            if not df.empty and "state_code" in df.columns:
                return df[df["state_code"] == config.STATE].copy().reset_index(drop=True)
            return df
        except Exception:
            return LocalBackend().provider_languages()

    def add_provider_language(
        self,
        provider_id: str,
        language: str,
        proficiency_level: str = "Bilingual Certified Staff",
        service_scope: str = "Direct Clinical Services",
        accepts_referrals: bool = True,
        notes: str = "",
    ) -> dict:
        lang_norm = str(language).strip().title()
        st = config.STATE
        dml = f"""
        MERGE `{config.PROJECT}.{config.DATASET}.provider_language_capabilities` T
        USING (
          SELECT '{provider_id}' AS provider_id, '{st}' AS state_code, '{lang_norm}' AS language,
                 '{proficiency_level}' AS proficiency_level, '{service_scope}' AS service_scope,
                 {str(bool(accepts_referrals)).upper()} AS accepts_referrals, '{notes}' AS notes
        ) S
        ON T.provider_id = S.provider_id AND LOWER(T.language) = LOWER(S.language)
        WHEN MATCHED THEN
          UPDATE SET proficiency_level = S.proficiency_level, service_scope = S.service_scope,
                     accepts_referrals = S.accepts_referrals, notes = S.notes
        WHEN NOT MATCHED THEN
          INSERT (provider_id, state_code, language, proficiency_level, service_scope, accepts_referrals, notes)
          VALUES (S.provider_id, S.state_code, S.language, S.proficiency_level, S.service_scope, S.accepts_referrals, S.notes)
        """
        try:
            self.client.query(dml).result()
        except Exception:
            pass

        LocalBackend().add_provider_language(
            provider_id, lang_norm, proficiency_level, service_scope, accepts_referrals, notes
        )
        self.clear_language_cache()
        return {
            "status": "success",
            "provider_id": provider_id,
            "language": lang_norm,
            "proficiency_level": proficiency_level,
            "service_scope": service_scope,
            "accepts_referrals": accepts_referrals,
        }


@lru_cache(maxsize=1)
def get_backend() -> BaseBackend:
    if config.BACKEND == "local":
        return LocalBackend()
    return BigQueryBackend()
