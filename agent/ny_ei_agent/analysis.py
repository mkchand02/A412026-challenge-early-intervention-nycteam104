"""Analysis shared by both data backends.

The graph traversal (which chains exist, how many hops, which candidate routes connect)
comes from GQL in data.py. This module turns those rows into the numbers the agents report.
Every function returns plain JSON-friendly dicts.
"""

from __future__ import annotations

import math
from typing import Iterable

import pandas as pd

from . import config

BOUNCE_PREFIX = "Re-Referral"
ELECTRONIC = "ehr_electronic_portal"


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def _py(v):
    """numpy scalars -> plain Python for JSON."""
    if hasattr(v, "item"):
        return v.item()
    return v


def _records(df: pd.DataFrame) -> list[dict]:
    return [{k: _py(v) for k, v in r.items()} for r in df.to_dict("records")]


# ---------------------------------------------------------------------------
# Chains (historical, correlated on case_chain_id)
# ---------------------------------------------------------------------------

def dedupe_paths(paths: pd.DataFrame) -> pd.DataFrame:
    """Keep the longest correlated path per chain (drops 3-hop prefixes of 4-hop chains)."""
    if paths.empty:
        return paths
    return (
        paths.sort_values(["chain_id", "n_hops"], ascending=[True, False])
        .drop_duplicates("chain_id")
        .reset_index(drop=True)
    )


def chain_table(data) -> pd.DataFrame:
    """One row per chain found by the graph, enriched with hop details."""
    chains = dedupe_paths(data.correlated_paths())
    h = data.hops()
    roles = data.providers().set_index("provider_id")["node_role"]
    rows = []
    for c in chains.itertuples():
        g = h[(h.case_chain_id == c.chain_id) & (h.hop_sequence <= c.n_hops)].sort_values("hop_sequence")
        hubs = [t for t in g.target_provider_id if roles.get(t) == "Multidisciplinary_Eval_Hub"]
        rows.append(
            {
                "chain_id": c.chain_id,
                "n_hops": int(c.n_hops),
                "chain_days": int(c.chain_days),
                "days_over": max(int(c.chain_days) - config.MAX_DAYS, 0),
                "breached": int(c.chain_days) > config.MAX_DAYS,
                "fax_hops": int((g.transmission_channel == "paper_fax").sum()),
                "bounces": int(g.handoff_reason.str.startswith(BOUNCE_PREFIX).sum()),
                "coordinator_id": g.iloc[0].target_provider_id,
                "out_channel": g.iloc[1].transmission_channel if len(g) > 1 else None,
                "first_hub": hubs[0] if hubs else None,
                "age_at_referral": int(g.iloc[0].child_age_months),  # hop-1 age; later hops can wrap
                "home_tract": g.iloc[0].child_home_tract_geoid,
                "concern_domain": g.iloc[0].concern_domain,
            }
        )
    return pd.DataFrame(rows)


def hop_trail(data, chain_id: str) -> list[dict]:
    h = data.hops()
    p = data.providers().set_index("provider_id")
    g = h[h.case_chain_id == chain_id].sort_values("hop_sequence")
    out, cum = [], 0
    for r in g.itertuples():
        cum += int(r.handoff_wait_days)
        out.append(
            {
                "hop": int(r.hop_sequence),
                "from": r.source_provider_id,
                "to": r.target_provider_id,
                "to_role": p.loc[r.target_provider_id, "node_role"] if r.target_provider_id in p.index else None,
                "channel": r.transmission_channel,
                "days": int(r.handoff_wait_days),
                "cumulative": cum,
                "bounce": str(r.handoff_reason).startswith(BOUNCE_PREFIX),
                "reason": r.handoff_reason,
            }
        )
    return out


def trail_text(trail: list[dict]) -> str:
    parts = []
    for t in trail:
        tag = " BOUNCE" if t["bounce"] else ""
        parts.append(f"{t['from'][-3:]} -[{t['channel']} {t['days']}d{tag}]-> {t['to'][-3:]}")
    return " | ".join(parts)


# ---------------------------------------------------------------------------
# T0 data-trap validation
# ---------------------------------------------------------------------------

def validate_data_traps(data) -> dict:
    tc = data.trap_counts()
    raw = data.correlated_paths()
    chains = chain_table(data)
    unc = data.uncorrelated_path_count()
    h = data.hops()
    wraps = 0
    for _, g in h.groupby("case_chain_id"):
        ages = g.sort_values("hop_sequence").child_age_months.tolist()
        wraps += any(b < a for a, b in zip(ages, ages[1:]))
    nsch = data.nsch()
    summary = {
        "chains": len(chains),
        "chains_3plus_hops": int((chains.n_hops >= 3).sum()),
        "breached_over_45d": int(chains.breached.sum()),
    }
    checks = [
        {
            "trap": "limited_english_rate is all zero",
            "value": f"{tc['lep_zero_tracts']} of {tc['tracts']} tracts are 0.0",
            "caught": tc["lep_zero_tracts"] == tc["tracts"],
            "what_we_do": "Never use it. Match language on each provider's bilingual_services_listed and the family's stated home language.",
        },
        {
            "trap": "NSCH is statewide (6 strata), not per tract",
            "value": f"{tc['nsch_rows']} strata; a join on state_code turns {tc['tracts']} tracts into {tc['naive_join_rows']} rows",
            "caught": tc["naive_join_rows"] == tc["tracts"] * tc["nsch_rows"],
            "what_we_do": "Report NSCH only as statewide context. Never join it to tracts.",
        },
        {
            "trap": "case_chain_id correlation across -{2,4}-> hops",
            "value": (
                f"uncorrelated paths {unc}; correlated paths {len(raw)} (prefix duplicates included); "
                f"distinct chains {summary['chains']}"
            ),
            "caught": (summary["chains"], summary["chains_3plus_hops"], summary["breached_over_45d"])
            == (config.EXPECTED_CHAINS, config.EXPECTED_CHAINS_3PLUS, config.EXPECTED_BREACHED),
            "what_we_do": "Every historical GQL query requires one case_chain_id per path and hop 1 as the start; we keep the longest path per chain.",
        },
        {
            "trap": "synthetic providers",
            "value": f"{tc['non_synthetic_nodes']} providers without a SYN-PROV- id",
            "caught": tc["non_synthetic_nodes"] == 0,
            "what_we_do": "All providers, agencies and chains are 100% synthetic. Tract data is real US Census ACS.",
        },
        {
            "trap": "child_age_months wraps inside a chain",
            "value": f"{wraps} chains where age goes down between hops",
            "caught": True,
            "what_we_do": "Use the age at hop 1 (the referral) only.",
        },
    ]
    return {
        "summary": summary,
        "expected": {
            "chains": config.EXPECTED_CHAINS,
            "chains_3plus_hops": config.EXPECTED_CHAINS_3PLUS,
            "breached_over_45d": config.EXPECTED_BREACHED,
        },
        "checks": checks,
        "all_passed": all(c["caught"] for c in checks),
        "nsch_statewide_context": [
            {
                "stratum": f"{r['household_income_fpl_band']}, {r['primary_home_language']}",
                "screening_rate_pct": round(float(r["standardized_screening_rate_pct"]) * 100, 1),
                "level": r["geographic_level"],
            }
            for r in _records(nsch)
        ],
    }


# ---------------------------------------------------------------------------
# T1/T2 breached chains and one chain's path
# ---------------------------------------------------------------------------

def breached_chains(data, min_hops: int = 3, limit: int = 10) -> dict:
    ct = chain_table(data)
    b = ct[(ct.breached) & (ct.n_hops >= min_hops)].sort_values("chain_days", ascending=False)
    rows = []
    for r in _records(b.head(max(1, limit))):
        trail = hop_trail(data, r["chain_id"])[: r["n_hops"]]
        r["hop_trail"] = trail_text(trail)
        rows.append(r)
    return {
        "breached_chains_total": int(len(b)),
        "distinct_chains_checked": int(len(ct)),
        "hop_count_of_breaches": {str(k): int(v) for k, v in b.n_hops.value_counts().sort_index().items()},
        "days_range": [int(b.chain_days.min()), int(b.chain_days.max())] if len(b) else None,
        "child_days_over_limit": int(b.days_over.sum()),
        "rows": rows,
        "correlation_ok": len(ct) == config.EXPECTED_CHAINS,
    }


def chain_path(data, chain_id: str) -> dict:
    found = data.chain_path(chain_id)
    if not found:
        return {"error": f"No chain {chain_id} in the graph."}
    trail = hop_trail(data, chain_id)
    total = trail[-1]["cumulative"] if trail else 0
    return {
        "chain_id": chain_id,
        "graph_n_hops": int(found["n_hops"]),
        "chain_days": total,
        "over_45": total > config.MAX_DAYS,
        "hops": trail,
        "rail": trail_text(trail),
    }


# ---------------------------------------------------------------------------
# T3 bounce hubs: flat view vs graph view
# ---------------------------------------------------------------------------

def bounce_hubs(data) -> dict:
    p = data.providers().copy()
    p["flat_rank"] = p.active_waitlist_count.rank(ascending=False, method="min").astype(int)
    ct = chain_table(data)
    g = (
        ct.groupby("coordinator_id")
        .agg(
            routed=("chain_id", "count"),
            breached=("breached", "sum"),
            breached_after_fax_out=("breached", lambda s: int((s & (ct.loc[s.index, "out_channel"] != ELECTRONIC)).sum())),
            breached_after_electronic_out=("breached", lambda s: int((s & (ct.loc[s.index, "out_channel"] == ELECTRONIC)).sum())),
            child_days_over_limit=("days_over", "sum"),
            avg_chain_days=("chain_days", "mean"),
        )
        .reset_index()
    )
    hubs_fed = (
        ct[ct.breached].groupby("coordinator_id")["first_hub"].apply(lambda s: sorted({x for x in s if x})).to_dict()
    )
    g["breached_into_hubs"] = g.coordinator_id.map(lambda c: hubs_fed.get(c, []))
    g = g.merge(
        p[["provider_id", "median_internal_wait_days", "active_waitlist_count", "flat_rank"]],
        left_on="coordinator_id",
        right_on="provider_id",
    ).drop(columns="provider_id")
    g["avg_chain_days"] = g.avg_chain_days.round(1)
    g = g.sort_values(["breached", "child_days_over_limit"], ascending=False)

    flat_top = p.sort_values("active_waitlist_count", ascending=False).head(5)
    # How every fax-out vs electronic-out chain ended (the headline separation).
    with_out = ct[ct.out_channel.notna()]
    by_channel = (
        with_out.groupby("out_channel")
        .agg(chains=("chain_id", "count"), breached=("breached", "sum"))
        .reset_index()
    )
    h = data.hops()
    bounce_edges = (
        h[h.handoff_reason.str.startswith(BOUNCE_PREFIX)]
        .groupby(["source_provider_id", "target_provider_id", "handoff_reason"])
        .size()
        .reset_index(name="times")
        .sort_values("times", ascending=False)
    )
    touched = set(h.source_provider_id) | set(h.target_provider_id)
    return {
        "graph_view_coordinators": _records(g),
        "flat_view_top5_by_waitlist": _records(
            flat_top[["provider_id", "node_role", "active_waitlist_count", "median_internal_wait_days", "flat_rank"]]
        ),
        "coordinator_outbound_channel_vs_breach": _records(by_channel),
        "bounce_edges": _records(bounce_edges),
        "providers_never_in_a_chain": sorted(set(p.provider_id) - touched),
    }


# ---------------------------------------------------------------------------
# T4 counterfactual fix
# ---------------------------------------------------------------------------

FIXES = ("electronic_intake", "bilingual_slot", "electronic_plus_precheck")


def _electronic_avgs(h: pd.DataFrame) -> dict[int, float]:
    e = h[h.transmission_channel == ELECTRONIC]
    pos = e.hop_sequence.clip(upper=3)
    return {int(k): float(v) for k, v in e.groupby(pos).handoff_wait_days.mean().items()}


def simulate_fix(data, node_id: str, fix: str) -> dict:
    if fix not in FIXES:
        return {"error": f"fix must be one of {FIXES}"}
    ct = chain_table(data)
    h = data.hops()
    eavg = _electronic_avgs(h)
    rows = []
    for c in ct.itertuples():
        g = h[(h.case_chain_id == c.chain_id) & (h.hop_sequence <= c.n_hops)]
        if not ((g.source_provider_id == node_id) | (g.target_provider_id == node_id)).any():
            continue
        cf = 0.0
        for r in g.itertuples():
            touches = node_id in (r.source_provider_id, r.target_provider_id)
            bounce = str(r.handoff_reason).startswith(BOUNCE_PREFIX)
            if bounce and (fix == "electronic_plus_precheck" or (fix == "bilingual_slot" and r.source_provider_id == node_id)):
                continue  # the pre-checked slot means this re-referral never happens
            if fix in ("electronic_intake", "electronic_plus_precheck") and touches and r.transmission_channel != ELECTRONIC:
                cf += eavg[min(int(r.hop_sequence), 3)]
            else:
                cf += float(r.handoff_wait_days)
        rows.append({"chain_id": c.chain_id, "actual_days": int(c.chain_days), "cf_days": round(cf, 1)})
    df = pd.DataFrame(rows)
    if df.empty:
        return {"node_id": node_id, "fix": fix, "chains_through_node": 0, "note": "No chain passes through this node."}
    before = int((df.actual_days > config.MAX_DAYS).sum())
    after = int((df.cf_days > config.MAX_DAYS).sum())
    cleared = df[(df.actual_days > config.MAX_DAYS) & (df.cf_days <= config.MAX_DAYS)].chain_id.tolist()
    statewide_before = int(ct.breached.sum())
    over_before = (df.actual_days - config.MAX_DAYS).clip(lower=0).sum()
    over_after = (df.cf_days - config.MAX_DAYS).clip(lower=0).sum()
    return {
        "node_id": node_id,
        "fix": fix,
        "chains_through_node": int(len(df)),
        "breached_before": before,
        "breached_after": after,
        "statewide_breached_before": statewide_before,
        "statewide_breached_after": statewide_before - len(cleared),
        "over_limit_child_days_saved": round(float(over_before - over_after), 1),
        "total_child_days_saved": round(float((df.actual_days - df.cf_days).sum()), 1),
        "cleared_chain_ids": cleared,
        "electronic_avg_days_by_hop": {str(k): round(v, 1) for k, v in eavg.items()},
        "per_chain": _records(df),
        "model": {
            "electronic_intake": "Fax/phone hops into or out of the node take the observed electronic average for that hop position.",
            "bilingual_slot": "The node's own outbound re-referral bounce disappears.",
            "electronic_plus_precheck": "Electronic intake AND the slot (bilingual, Medicaid) is confirmed before forwarding, so the chain's bounce hop disappears.",
        }[fix],
    }


# ---------------------------------------------------------------------------
# T5 prospective routing for one child (no audit_* anywhere in here)
# ---------------------------------------------------------------------------

def _eligible(p: pd.Series, needs_medicaid: bool, needs_bilingual: bool) -> list[str]:
    bad = []
    if not p.part_c_vendor_enrolled:
        bad.append("not Part C vendor enrolled")
    if needs_medicaid and not p.accepts_medicaid:
        bad.append("no Medicaid")
    if needs_bilingual and p.node_role != "Part_C_Intake_Coordinator" and not p.bilingual_services_listed:
        bad.append("no bilingual services")
    return bad


def find_pathways(
    data,
    referring_clinic_id: str,
    home_tract_geoid: str,
    child_age_months: int,
    needs_medicaid: bool = True,
    needs_bilingual: bool = True,
    has_vehicle: bool | None = None,
    electronic_only: bool = True,
) -> dict:
    tract = data.route_tract(home_tract_geoid)
    if tract is None:
        return {"error": f"Tract {home_tract_geoid} is not in the {config.STATE} ACS table."}
    prov = data.providers().set_index("provider_id")
    if referring_clinic_id not in prov.index:
        return {"error": f"Clinic {referring_clinic_id} is not in the provider directory."}
    cand = data.route_candidates(referring_clinic_id)
    h = data.hops()
    bounce_sources = sorted(set(h[h.handoff_reason.str.startswith(BOUNCE_PREFIX)].source_provider_id))

    def summarize(strict: bool) -> pd.DataFrame:
        c = cand.copy()
        if c.empty:
            return c
        for i in (1, 2, 3):
            c = c[~c[f"r{i}"].astype(str).str.startswith(BOUNCE_PREFIX)]
        if strict and electronic_only:
            for i in (1, 2, 3):
                c = c[c[f"c{i}"] == ELECTRONIC]
        if c.empty:
            return c
        c = c.assign(path_days=c.d1 + c.d2 + c.d3, non_electronic=(c[["c1", "c2", "c3"]] != ELECTRONIC).any(axis=1))
        s = (
            c.groupby(["coord_id", "hub_id", "vendor_id"])
            .agg(expected_days=("path_days", "mean"), evidence_paths=("path_days", "size"),
                 any_non_electronic=("non_electronic", "any"),
                 d1=("d1", "mean"), d2=("d2", "mean"), d3=("d3", "mean"))
            .reset_index()
        )
        out = []
        for r in s.itertuples():
            reasons = []
            for node in (r.coord_id, r.hub_id, r.vendor_id):
                bad = _eligible(prov.loc[node], needs_medicaid, needs_bilingual)
                if bad:
                    reasons.append(f"{node[-3:]}: {', '.join(bad)}")
            if r.hub_id in bounce_sources:
                reasons.append(f"hub {r.hub_id[-3:]} is a historical bounce source")
            if r.vendor_id in bounce_sources:
                reasons.append(f"vendor {r.vendor_id[-3:]} is a historical bounce source")
            if r.any_non_electronic:
                reasons.append("uses fax/phone handoffs")
            if r.expected_days > config.MAX_DAYS:
                reasons.append(f"{r.expected_days:.1f} d > {config.MAX_DAYS}")
            hub, ven = prov.loc[r.hub_id], prov.loc[r.vendor_id]
            out.append(
                {
                    "route": [referring_clinic_id, r.coord_id, r.hub_id, r.vendor_id],
                    "coord_id": r.coord_id,
                    "hub_id": r.hub_id,
                    "vendor_id": r.vendor_id,
                    "expected_days": round(float(r.expected_days), 1),
                    "segment_days": [round(float(r.d1), 1), round(float(r.d2), 1), round(float(r.d3), 1)],
                    "evidence_paths": int(r.evidence_paths),
                    "hub_km": round(_km(tract["latitude"], tract["longitude"], hub.latitude, hub.longitude), 1),
                    "vendor_km": round(_km(tract["latitude"], tract["longitude"], ven.latitude, ven.longitude), 1),
                    "hub_county": hub.county_name,
                    "checks": {
                        "medicaid": bool(all(prov.loc[n].accepts_medicaid for n in (r.coord_id, r.hub_id, r.vendor_id))),
                        "part_c_vendor": bool(all(prov.loc[n].part_c_vendor_enrolled for n in (r.coord_id, r.hub_id, r.vendor_id))),
                        "bilingual_hub_and_vendor": bool(hub.bilingual_services_listed and ven.bilingual_services_listed),
                    },
                    "compliant": not reasons,
                    "reject_reasons": reasons,
                }
            )
        df = pd.DataFrame(out)
        return df

    strict = summarize(True)
    strict_ok = strict[strict.compliant] if not strict.empty else strict
    if not strict_ok.empty:
        strict_ok = strict_ok.sort_values(["expected_days", "hub_km", "vendor_km"])
    relaxed = summarize(False)
    alternatives = []
    if not relaxed.empty:
        keys = {tuple(r) for r in strict_ok.route} if not strict_ok.empty else set()
        rel = relaxed[[tuple(r) not in keys for r in relaxed.route]].sort_values(["expected_days", "hub_km"])
        alternatives = _records(rel.head(3))

    # Router tie-break: within 2 days of the fastest, prefer the closer hub, then the closer vendor.
    # Age-out risk: always the fastest compliant route, even if farther.
    choice = None
    if not strict_ok.empty:
        if child_age_months >= config.AGE_OUT_RISK_MONTHS:
            choice = _records(strict_ok.head(1))[0]
        else:
            best = strict_ok.expected_days.min()
            near = strict_ok[strict_ok.expected_days <= best + 2].sort_values(["hub_km", "vendor_km", "expected_days"])
            choice = _records(near.head(1))[0]
    others = []
    if choice is not None:
        rest = strict_ok[[tuple(r) != tuple(choice["route"]) for r in strict_ok.route]]
        others = _records(rest.head(3))

    zero_vehicle_rate = float(tract["no_vehicle_rate"])
    zero_vehicle = (has_vehicle is False) or (has_vehicle is None and zero_vehicle_rate > config.ZERO_VEHICLE_TRACT_RATE)
    exp = choice["expected_days"] if choice else None
    flags = {
        "age_out_risk": child_age_months >= config.AGE_OUT_RISK_MONTHS,
        "transition_due": child_age_months >= config.TRANSITION_DUE_MONTHS,
        "projected_age_at_ifsp_months": round(child_age_months + exp / 30.4, 1) if exp else None,
        "months_of_part_c_left_after_ifsp": round(config.AGE_OUT_MONTHS - child_age_months - exp / 30.4, 1) if exp else None,
        "zero_vehicle": zero_vehicle,
        "zero_vehicle_source": "family said no car" if has_vehicle is False else (
            f"tract rate {zero_vehicle_rate:.0%} (ask the family)" if has_vehicle is None else "family has a car"),
        "travel_flag": bool(choice and zero_vehicle and choice["hub_km"] > config.HUB_TRAVEL_FLAG_KM),
        "never_default_in_person": bool(choice and choice["hub_km"] > config.NEVER_DEFAULT_IN_PERSON_KM),
        "vendor_far": bool(choice and choice["vendor_km"] > config.NEVER_DEFAULT_IN_PERSON_KM),
    }
    clinic = prov.loc[referring_clinic_id]
    return {
        "child": {
            "referring_clinic_id": referring_clinic_id,
            "clinic_bilingual": bool(clinic.bilingual_services_listed),
            "home_tract": home_tract_geoid,
            "county": tract["county_name"],
            "tract_children_under_5": int(tract["children_under_5_count"]),
            "tract_poverty_rate": round(float(tract["poverty_rate"]), 3),
            "tract_no_vehicle_rate": round(zero_vehicle_rate, 3),
            "age_months": child_age_months,
            "needs_medicaid": needs_medicaid,
            "needs_bilingual": needs_bilingual,
        },
        "compliant_found": choice is not None,
        "recommended": choice,
        "other_compliant": others,
        "rejected_alternatives": alternatives,
        "flags": flags,
        "bounce_sources_excluded": bounce_sources,
        "method": (
            "Uncorrelated graph search anchored at the referring clinic (Clinic -> Coordinator -> Eval Hub -> Vendor). "
            "Expected days = average historical wait per segment. Bounce edges dropped; strict pass is electronic-only."
        ),
    }


# ---------------------------------------------------------------------------
# T6 post-output equity audit (the ONLY function that reads audit_* columns)
# ---------------------------------------------------------------------------

def equity_audit(data, cleared_chain_ids: Iterable[str] | None = None) -> dict:
    cleared = set(cleared_chain_ids or [])
    ct = chain_table(data)
    t = data.equity_tracts().set_index("census_tract_geoid")
    prov = data.providers().set_index("provider_id")
    ct = ct.join(t, on="home_tract")

    def km_hub(r):
        if not r.first_hub or r.first_hub not in prov.index or pd.isna(r.latitude):
            return None
        hub = prov.loc[r.first_hub]
        return _km(r.latitude, r.longitude, hub.latitude, hub.longitude)

    ct["km_to_first_eval_hub"] = ct.apply(km_hub, axis=1)
    ct["breached_after_fix"] = ct.breached & ~ct.chain_id.isin(cleared)

    def group(col: str) -> list[dict]:
        out = []
        for flag, g in ct.groupby(col):
            out.append(
                {
                    "status": "Breached >45d" if flag else "Timely",
                    "chains": int(len(g)),
                    "poverty_pct": round(float(g.poverty_rate.mean()) * 100, 1),
                    "no_vehicle_pct": round(float(g.no_vehicle_rate.mean()) * 100, 1),
                    "audit_hispanic_pct": round(float(g.audit_hispanic_share.mean()) * 100, 1),
                    "audit_black_pct": round(float(g.audit_black_share.mean()) * 100, 1),
                    "audit_white_pct": round(float(g.audit_white_share.mean()) * 100, 1),
                    "audit_asian_pct": round(float(g.audit_asian_share.mean()) * 100, 1),
                    "audit_indigenous_pct": round(float(g.audit_indigenous_share.mean()) * 100, 1),
                    "avg_km_to_first_eval_hub": round(float(g.km_to_first_eval_hub.dropna().mean()), 0)
                    if g.km_to_first_eval_hub.notna().any() else None,
                }
            )
        return out

    by_county = (
        ct.groupby("county_name")
        .agg(chains=("chain_id", "count"), breached_before=("breached", "sum"), breached_after=("breached_after_fix", "sum"))
        .reset_index()
    )
    far = ct[ct.km_to_first_eval_hub > 50]
    return {
        "before": group("breached"),
        "after_fix": group("breached_after_fix") if cleared else None,
        "cleared_chain_ids": sorted(cleared),
        "by_county": _records(by_county),
        "breached_chains_sent_over_50km": int((far.breached).sum()),
        "chains_sent_over_50km": int(len(far)),
        "sample_size_note": f"{len(ct)} synthetic chains on real ACS tracts: directional, not statistically conclusive.",
    }
