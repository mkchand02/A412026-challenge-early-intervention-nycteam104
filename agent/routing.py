"""Triage, routing and network-audit logic shared by both backends.

Rules enforced here in code (not only in prompts):
  * A recommended route never exceeds the 45-day clock and never lacks a required
    Medicaid / Part C enrollment / bilingual match.
  * Routing reads only queries.TRACT_ROUTING_COLUMNS. audit_* columns are loaded
    only by equity_audit(), which runs after recommendations exist.
  * limited_english_rate (all 0.0 in this ACS extract) is never read; language
    comes from the family.
  * NSCH statewide strata are never joined to tracts.
"""

from __future__ import annotations

import re
from collections import defaultdict

import pandas as pd

from . import config
from .backend import (
    BOUNCE_PREFIX,
    CLINIC,
    COORDINATOR,
    EVAL_HUB,
    VENDOR,
    BaseBackend,
)

GEOID_RE = re.compile(r"^\d{11}$")
PROVIDER_RE = re.compile(r"SYN-PROV-[A-Z]{2}-\d{3}")
EVAL_BOUNCE = "Re-Referral Bounce: Evaluator"
THERAPY_BOUNCE = "Re-Referral Bounce: Therapy"
CONCERN_DOMAINS = [
    "Expressive Speech/Language",
    "Social-Communication / Autism Screen",
    "Motor Milestone Delay",
    "Feeding & Sensory",
]
SYNTHETIC_NOTE = (
    "All providers (SYN-PROV-*), agencies (SYN-PARTC-*) and referral chains are 100% synthetic. "
    "Tract demographics are real US Census ACS data."
)


# ----------------------------------------------------------------------------- helpers
def _r(x, nd=1):
    if x is None or (isinstance(x, float) and pd.isna(x)):
        return None
    return round(float(x), nd)


def _name(b: BaseBackend, pid: str) -> str:
    try:
        return str(b.provider_index().at[pid, "synthetic_organization_name"])
    except KeyError:
        return pid


def _normalize_language(lang: str) -> str:
    l = (lang or "").strip().title()
    if not l or l.lower() in ("english", "en", "eng"):
        return "English"
    if l.lower() in ("spanish", "es", "spa", "espanol", "español"):
        return "Spanish"
    if l.lower() in ("portuguese", "pt", "por", "português"):
        return "Portuguese"
    if l.lower() in ("mandarin", "cmn", "zh", "chinese"):
        return "Mandarin"
    if l.lower() in ("cantonese", "yue"):
        return "Cantonese"
    return l


def _needs_bilingual(home_language: str) -> bool:
    return _normalize_language(home_language) != "English"


def _normalize_geoid(geoid) -> str:
    return str(geoid).strip().zfill(11) if str(geoid).strip().isdigit() else str(geoid).strip()


def _tract_row(b: BaseBackend, geoid: str) -> dict | None:
    t = b.tracts(include_audit=False)
    hit = t[t["census_tract_geoid"] == geoid]
    return None if hit.empty else hit.iloc[0].to_dict()


def _agency_for_county(b: BaseBackend, county_name: str) -> dict | None:
    short = (county_name or "").replace(" County", "").strip()
    for a in b.agencies().itertuples():
        if short and short.lower() in str(a.served_counties).lower():
            timely = a.initial_ifsp_within_45_days_count / max(a.evaluations_completed_count, 1)
            return {
                "agency_id": a.agency_id,
                "agency_name": a.synthetic_agency_name,
                "timely_45_day_ifsp_rate_pct": _r(100 * timely),
                "ifsp_delayed_capacity_count": int(a.ifsp_delayed_capacity_count),
            }
    return None


# ----------------------------------------------------------------------------- chains
def chain_table(b: BaseBackend) -> pd.DataFrame:
    """Graph-traced episodes (2-4 hops, correlated on case_chain_id) plus hop detail."""
    chains = b.traced_chains(2, 4).copy()
    e = b.handoffs().sort_values(["case_chain_id", "hop_sequence"])
    hops_by_chain = {cid: g.to_dict("records") for cid, g in e.groupby("case_chain_id")}
    chains["hops"] = chains["case_chain_id"].map(lambda c: hops_by_chain[c][: 4])
    chains["hops"] = [h[: int(n)] for h, n in zip(chains["hops"], chains["total_hops"])]
    chains["node_path"] = chains["hops"].map(lambda hs: [hs[0]["source_provider_id"]] + [h["target_provider_id"] for h in hs])
    first = chains["hops"].map(lambda hs: hs[0])
    chains["child_home_tract_geoid"] = first.map(lambda h: h["child_home_tract_geoid"])
    chains["child_age_months"] = first.map(lambda h: int(h["child_age_months"]))
    chains["concern_domain"] = first.map(lambda h: h["concern_domain"])
    chains["breached"] = chains["chain_wait_days"] > config.CLOCK_DAYS
    chains["days_over_45"] = (chains["chain_wait_days"] - config.CLOCK_DAYS).clip(lower=0)
    return chains


def _hop_view(b: BaseBackend, h: dict) -> dict:
    return {
        "hop": int(h["hop_sequence"]),
        "from": h["source_provider_id"],
        "to": h["target_provider_id"],
        "to_name": _name(b, h["target_provider_id"]),
        "channel": h["transmission_channel"],
        "reason": h["handoff_reason"],
        "days": int(h["handoff_wait_days"]),
    }


def trace_breached_chains(b: BaseBackend, min_hops: int = 3, max_hops: int = 4, top_n: int = 10) -> dict:
    ch = chain_table(b)
    sel = ch[(ch["total_hops"] >= min_hops) & (ch["total_hops"] <= max_hops)]
    breached = sel[sel["breached"]].sort_values("chain_wait_days", ascending=False)
    out = []
    for r in breached.head(top_n).itertuples():
        cum, hops = 0, []
        for h in r.hops:
            cum += int(h["handoff_wait_days"])
            hv = _hop_view(b, h)
            hv["cumulative_days"] = cum
            hops.append(hv)
        out.append(
            {
                "case_chain_id": r.case_chain_id,
                "total_hops": int(r.total_hops),
                "chain_wait_days": int(r.chain_wait_days),
                "days_over_45": int(r.days_over_45),
                "fax_hops": int(r.fax_hops),
                "bounce_hops": int(r.bounce_hops),
                "intake_coordinator": r.node_path[1],
                "child_age_months": r.child_age_months,
                "hops": hops,
            }
        )
    by_coord = (
        breached.assign(coord=breached["node_path"].map(lambda p: p[1]))
        .groupby("coord")
        .agg(breached_chains=("case_chain_id", "size"), child_days_over_45=("days_over_45", "sum"))
        .sort_values("child_days_over_45", ascending=False)
        .reset_index()
        .to_dict("records")
    )
    return {
        "method": "ISO GQL -[ReferralHandoff]->{2,4} correlated on case_chain_id across every hop",
        "chains_traced": int(len(ch)),
        "chains_in_hop_range": int(len(sel)),
        "breached_in_hop_range": int(len(breached)),
        "breached_all_lengths": int(ch["breached"].sum()),
        "breached_by_intake_coordinator": [{k: (int(v) if k != "coord" else v) for k, v in d.items()} for d in by_coord],
        "longest_breaches": out,
    }


# ----------------------------------------------------------------------------- bounce hubs
def bounce_hubs(b: BaseBackend, top_n: int = 5) -> dict:
    ch = chain_table(b)
    prov = b.provider_index()
    e = b.handoffs()
    stats: dict[str, dict] = defaultdict(lambda: {"chains": 0, "breached": 0, "days_over": 0, "bounce_chains": 0})
    for r in ch.itertuples():
        for node in dict.fromkeys(r.node_path[1:-1]):  # intermediates, de-duplicated
            s = stats[node]
            s["chains"] += 1
            s["breached"] += int(r.breached)
            s["days_over"] += int(r.days_over_45)
            s["bounce_chains"] += int(r.bounce_hops > 0)

    waitlist_rank = prov["active_waitlist_count"].rank(ascending=False, method="min")
    rows = []
    for node, s in stats.items():
        out_e = e[e["source_provider_id"] == node]
        role = prov.at[node, "node_role"]
        rows.append(
            {
                "provider_id": node,
                "name": _name(b, node),
                "node_role": role,
                "layer": "upstream routing decision"
                if role == COORDINATOR
                else ("downstream evaluation queue" if role == EVAL_HUB else "therapy placement"),
                "chains_routed": s["chains"],
                "breached_chains": s["breached"],
                "breach_rate_pct": _r(100 * s["breached"] / s["chains"]),
                "child_days_over_45": s["days_over"],
                "chains_with_re_referral_bounce": s["bounce_chains"],
                "outgoing_paper_fax_share_pct": _r(100 * (out_e["transmission_channel"] == "paper_fax").mean()) if len(out_e) else None,
                "flat_table_median_internal_wait_days": int(prov.at[node, "median_internal_wait_days"]),
                "flat_table_active_waitlist": int(prov.at[node, "active_waitlist_count"]),
                "flat_table_waitlist_rank_of_30": int(waitlist_rank[node]),
                "bilingual_services_listed": bool(prov.at[node, "bilingual_services_listed"]),
            }
        )
    df = pd.DataFrame(rows).sort_values(["child_days_over_45", "breached_chains"], ascending=False)
    coords = df[df["node_role"] == COORDINATOR]
    flat = prov.sort_values("active_waitlist_count", ascending=False).head(3)
    flat_view = []
    for pid, p in flat.iterrows():
        hit = df[df["provider_id"] == pid]
        flat_view.append(
            {
                "provider_id": pid,
                "node_role": p["node_role"],
                "active_waitlist": int(p["active_waitlist_count"]),
                "bilingual_services_listed": bool(p["bilingual_services_listed"]),
                "breached_chains_through_it": int(hit["breached_chains"].iloc[0]) if len(hit) else 0,
            }
        )
    top_coord = coords.iloc[0].to_dict() if len(coords) else None
    return {
        "method": "Intermediate CareNodes on graph-traced chains (case_chain_id correlated), ranked by child-days over 45",
        "top_upstream_bounce_hub": top_coord,
        "intake_coordinators_ranked": coords.head(top_n).to_dict("records"),
        "all_intermediates_ranked": df.head(top_n).to_dict("records"),
        "what_a_flat_waitlist_sort_points_at": flat_view,
        "interpretation_hint": (
            "Eval hubs and vendors with long waitlists are downstream symptoms. Coordinators decide the "
            "next hop; a coordinator with a short internal wait whose paper_fax handoffs feed saturated or "
            "non-bilingual hubs drives the multi-hop breaches."
        ),
    }


# ----------------------------------------------------------------------------- counterfactuals
FIXES_BY_ROLE = {
    COORDINATOR: ["e_referral_bilingual_precheck", "e_referral"],
    EVAL_HUB: ["bilingual_eval_slot", "e_referral"],
    VENDOR: ["medicaid_credential_fix"],
}


def _eportal_means(b: BaseBackend) -> tuple[dict, float]:
    e = b.handoffs()
    e = e[(e["transmission_channel"] == "ehr_electronic_portal") & ~e["handoff_reason"].str.startswith(BOUNCE_PREFIX)]
    roles = b.provider_index()["node_role"]
    e = e.assign(sr=e["source_provider_id"].map(roles), tr=e["target_provider_id"].map(roles))
    by_pair = e.groupby(["sr", "tr"])["handoff_wait_days"].mean().to_dict()
    return by_pair, float(e["handoff_wait_days"].mean())


def _apply_fix(hops: list[dict], node: str, fix: str, b: BaseBackend, ep: tuple[dict, float]) -> list[dict]:
    roles = b.provider_index()["node_role"]
    by_pair, global_ep = ep
    es = b.edge_stats().set_index(["source_provider_id", "target_provider_id"])["mean_days"]

    def eportal(src, tgt):
        return by_pair.get((roles.get(src), roles.get(tgt)), global_ep)

    out, i = [], 0
    while i < len(hops):
        h = dict(hops[i])
        nxt = hops[i + 1] if i + 1 < len(hops) else None
        if fix == "e_referral_bilingual_precheck" and h["source_provider_id"] == node and nxt is not None and str(nxt["handoff_reason"]).startswith(EVAL_BOUNCE):
            # coordinator checks bilingual slot availability first and e-refers straight to the hub that can see the child
            h.update(target_provider_id=nxt["target_provider_id"], transmission_channel="ehr_electronic_portal",
                     handoff_wait_days=eportal(node, nxt["target_provider_id"]), handoff_reason="(fix) pre-checked e-referral")
            out.append(h)
            i += 2
            continue
        if fix in ("e_referral", "e_referral_bilingual_precheck") and h["source_provider_id"] == node and h["transmission_channel"] == "paper_fax":
            h.update(transmission_channel="ehr_electronic_portal", handoff_wait_days=eportal(node, h["target_provider_id"]))
        if fix == "bilingual_eval_slot" and h["source_provider_id"] == node and str(h["handoff_reason"]).startswith(EVAL_BOUNCE):
            # child is evaluated here; the following hub->vendor hop now leaves from this hub
            if nxt is not None:
                n2 = dict(nxt)
                key = (node, n2["target_provider_id"])
                n2.update(source_provider_id=node, handoff_wait_days=float(es[key]) if key in es.index else n2["handoff_wait_days"])
                out.append(n2)
            i += 2
            continue
        if fix == "medicaid_credential_fix" and h["source_provider_id"] == node and str(h["handoff_reason"]).startswith(THERAPY_BOUNCE):
            i += 1  # therapy starts at this vendor; the credential-hold bounce disappears
            continue
        out.append(h)
        i += 1
    return out


def _simulate_one(b: BaseBackend, ch: pd.DataFrame, node: str, fix: str, ep) -> dict:
    before_breach = after_breach = 0
    before_over = after_over = 0.0
    total_saved = 0.0
    affected = []
    for r in ch.itertuples():
        if node not in r.node_path:
            continue
        new_hops = _apply_fix(r.hops, node, fix, b, ep)
        before = float(r.chain_wait_days)
        after = float(sum(h["handoff_wait_days"] for h in new_hops))
        before_breach += before > config.CLOCK_DAYS
        after_breach += after > config.CLOCK_DAYS
        before_over += max(0.0, before - config.CLOCK_DAYS)
        after_over += max(0.0, after - config.CLOCK_DAYS)
        total_saved += before - after
        if after < before:
            affected.append({"case_chain_id": r.case_chain_id, "hops_before": int(r.total_hops), "hops_after": len(new_hops),
                             "days_before": int(before), "days_after": _r(after)})
    return {
        "provider_id": node,
        "name": _name(b, node),
        "fix": fix,
        "chains_through_node": int(sum(node in p for p in ch["node_path"])),
        "breaches_before": int(before_breach),
        "breaches_after": int(after_breach),
        "breaches_avoided": int(before_breach - after_breach),
        "delayed_child_days_saved": _r(before_over - after_over),
        "total_wait_days_saved": _r(total_saved),
        "example_chains": sorted(affected, key=lambda a: a["days_after"] - a["days_before"])[:3],
    }


def simulate_hub_fix(b: BaseBackend, provider_id: str = "", fix: str = "auto", top_n: int = 5) -> dict:
    ch = chain_table(b)
    ep = _eportal_means(b)
    roles = b.provider_index()["node_role"]
    note = (
        "Counterfactual replays the graph-traced historical chains. Re-priced handoffs use the observed mean "
        "e-portal wait for the same role pair; removed hops are re-referral bounces the fix would prevent. "
        "Estimates, not guarantees."
    )
    if provider_id:
        if provider_id not in roles.index:
            return {"error": f"Unknown provider_id {provider_id}"}
        fixes = FIXES_BY_ROLE.get(roles[provider_id], []) if fix in ("", "auto") else [fix]
        if not fixes:
            return {"error": f"No modelled fix for a {roles[provider_id]}"}
        results = sorted((_simulate_one(b, ch, provider_id, f, ep) for f in fixes), key=lambda d: -d["delayed_child_days_saved"])
        return {"results": results, "state_breaches_before": int(ch["breached"].sum()), "note": note}

    results = []
    intermediates = {n for p in ch["node_path"] for n in p[1:-1]}
    for node in intermediates:
        for f in FIXES_BY_ROLE.get(roles[node], []):
            if fix not in ("", "auto") and f != fix:
                continue
            results.append(_simulate_one(b, ch, node, f, ep))
    results.sort(key=lambda d: (-d["delayed_child_days_saved"], -d["breaches_avoided"]))
    return {
        "ranking": [{k: v for k, v in d.items() if k != "example_chains"} for d in results[:top_n]],
        "best_single_fix": results[0] if results else None,
        "state_breaches_before": int(ch["breached"].sum()),
        "note": note,
    }


# ----------------------------------------------------------------------------- intake
def check_referral_packet(
    b: BaseBackend,
    home_tract_geoid: str,
    child_age_months: int,
    home_language: str,
    has_medicaid: bool,
    concern_domain: str,
    referring_clinic_id: str = "",
    family_has_vehicle: str = "unknown",
) -> dict:
    missing, warnings = [], []
    geoid = _normalize_geoid(home_tract_geoid) if home_tract_geoid else ""
    if not geoid:
        missing.append("home_tract_geoid")
    elif not GEOID_RE.match(geoid):
        warnings.append("home_tract_geoid must be an 11-character string (keep leading zeros)")
    elif geoid[:2] != str(b.tracts()["census_tract_geoid"].iloc[0])[:2]:
        warnings.append(f"Tract {geoid} is outside the loaded state ({config.STATE})")
    elif _tract_row(b, geoid) is None:
        warnings.append(f"Tract {geoid} not found in the ACS extract for {config.STATE}")
    if not home_language:
        missing.append("home_language")
    if concern_domain and concern_domain not in CONCERN_DOMAINS:
        warnings.append(f"concern_domain '{concern_domain}' is not one of {CONCERN_DOMAINS}")
    if not concern_domain:
        missing.append("concern_domain")

    age = int(child_age_months) if child_age_months is not None else -1
    months_left = config.PART_C_AGE_LIMIT_MONTHS - age if age >= 0 else None
    if age < 0:
        missing.append("child_age_months")
    eligible_age = 0 <= age < config.PART_C_AGE_LIMIT_MONTHS
    aging_out = age >= config.AGING_OUT_WARNING_MONTHS and eligible_age
    if age >= config.PART_C_AGE_LIMIT_MONTHS:
        warnings.append("Child is 36+ months: not Part C eligible; refer to the school district (IDEA Part B preschool).")
    if aging_out:
        warnings.append(
            f"Aging-out urgency: {months_left} month(s) left in Part C. Start the IFSP transition conference "
            "and notify the school district now; prioritise the fastest compliant route."
        )

    clinic = None
    lang_norm = _normalize_language(home_language)
    lang_info = {}
    if home_language:
        prov_for_lang = b.providers_for_language(lang_norm)
        lang_info = {
            "requested_language": lang_norm,
            "network_providers_count": len(prov_for_lang),
        }
        if lang_norm != "English" and len(prov_for_lang) == 0:
            warnings.append(
                f"Language alert: No network providers currently list {lang_norm} in the provider language directory. "
                "Referral will require tele-assessment with certified interpreter or out-of-network escalation."
            )

    if referring_clinic_id:
        prov = b.provider_index()
        if referring_clinic_id not in prov.index:
            warnings.append(f"Unknown referring clinic {referring_clinic_id}")
        else:
            p = prov.loc[referring_clinic_id]
            clinic_langs = b.supported_languages_for_provider(referring_clinic_id)
            clinic = {
                "provider_id": referring_clinic_id,
                "name": p["synthetic_organization_name"],
                "bilingual_services_listed": bool(p["bilingual_services_listed"]),
                "supported_languages": clinic_langs,
                "accepts_medicaid": bool(p["accepts_medicaid"]),
            }
            if _needs_bilingual(home_language) and lang_norm not in clinic_langs and not p["bilingual_services_listed"]:
                warnings.append("Referring clinic lists no bilingual services: confirm the family's language on the packet before it is sent.")

    return {
        "packet_complete": not missing,
        "missing_fields": missing,
        "warnings": warnings,
        "child_profile": {
            "home_tract_geoid": geoid,
            "child_age_months": age if age >= 0 else None,
            "months_left_in_part_c": months_left,
            "part_c_age_eligible": eligible_age,
            "aging_out_urgent": aging_out,
            "home_language": home_language,
            "needs_bilingual_services": _needs_bilingual(home_language),
            "has_medicaid": bool(has_medicaid),
            "concern_domain": concern_domain,
            "family_has_vehicle": family_has_vehicle,
            "referring_clinic": clinic,
        },
        "data_rules": [
            "Language comes from the family, not ACS limited_english_rate (all 0.0 in this extract).",
            "Demographic audit_* fields are not used for intake or routing.",
        ],
    }


def tract_context(b: BaseBackend, home_tract_geoid: str) -> dict:
    geoid = _normalize_geoid(home_tract_geoid)
    t = _tract_row(b, geoid)
    if t is None:
        return {"error": f"Tract {geoid} not found in the {config.STATE} ACS extract (11-char GEOID string expected)."}
    dist = b.distances_km(float(t["latitude"]), float(t["longitude"]))
    prov = b.providers()
    clinics = prov[prov["node_role"] == CLINIC].assign(km=lambda d: d["provider_id"].map(dist)).sort_values("km").head(3)
    hubs = prov[prov["node_role"] == EVAL_HUB].assign(km=lambda d: d["provider_id"].map(dist)).sort_values("km").head(4)
    return {
        "census_tract_geoid": geoid,
        "county": t["county_name"],
        "children_under_5": int(t["children_under_5_count"]),
        "poverty_rate_pct": _r(100 * t["poverty_rate"]),
        "zero_vehicle_household_rate_pct": _r(100 * t["no_vehicle_rate"]),
        "public_assistance_rate_pct": _r(100 * t["assistance_rate"]),
        "transport_guardrail_active": bool(t["no_vehicle_rate"] >= config.TRANSPORT_NO_VEHICLE_RATE),
        "regional_part_c_agency": _agency_for_county(b, t["county_name"]),
        "nearest_clinics": [
            {"provider_id": r.provider_id, "km": _r(r.km), "bilingual": bool(r.bilingual_services_listed)} for r in clinics.itertuples()
        ],
        "nearest_eval_hubs": [
            {"provider_id": r.provider_id, "km": _r(r.km), "bilingual": bool(r.bilingual_services_listed),
             "median_internal_wait_days": int(r.median_internal_wait_days)} for r in hubs.itertuples()
        ],
        "source": "US Census ACS 5-Year (real). Providers are synthetic.",
    }


# ----------------------------------------------------------------------------- prospective routing
def find_compliant_pathways(
    b: BaseBackend,
    home_tract_geoid: str,
    needs_medicaid: bool,
    home_language: str,
    referring_clinic_id: str = "",
    require_evaluation: bool = True,
    family_has_vehicle: str = "unknown",
    child_age_months: int = 0,
    top_n: int = 3,
) -> dict:
    geoid = _normalize_geoid(home_tract_geoid)
    tract = _tract_row(b, geoid)
    if tract is None:
        return {"error": f"Tract {geoid} not found in the {config.STATE} ACS extract."}
    prov = b.provider_index()
    dist = b.distances_km(float(tract["latitude"]), float(tract["longitude"]))
    es = b.edge_stats().set_index(["source_provider_id", "target_provider_id"])
    ch = chain_table(b)
    coord_hist = ch.assign(coord=ch["node_path"].map(lambda p: p[1])).groupby("coord")["breached"].mean().to_dict()

    bilingual = _needs_bilingual(home_language)
    no_car = str(family_has_vehicle).lower() in ("no", "false", "0") or (
        str(family_has_vehicle).lower() not in ("yes", "true", "1") and tract["no_vehicle_rate"] >= config.TRANSPORT_NO_VEHICLE_RATE
    )

    cands = b.candidate_paths(3)
    if require_evaluation:
        cands = cands[cands["n_hops"] == 3]
    if referring_clinic_id:
        cands = cands[cands["clinic_id"] == referring_clinic_id]
    if cands.empty:
        return {"error": "No candidate graph paths for these inputs.", "referring_clinic_id": referring_clinic_id}

    compliant, rejected = [], []
    for c in cands.itertuples():
        nodes = [c.clinic_id, c.coord_id] + ([c.hub_id] if c.hub_id else []) + [c.vendor_id]
        reasons = []
        if c.est_days > config.CLOCK_DAYS:
            reasons.append(f"exceeds 45-day clock (~{c.est_days:.0f} days)")
        if needs_medicaid:
            bad = [n for n in nodes if not prov.at[n, "accepts_medicaid"]]
            if bad:
                reasons.append(f"Medicaid not accepted at {', '.join(bad)}")
        not_enrolled = [n for n in nodes[1:] if not prov.at[n, "part_c_vendor_enrolled"]]
        if not_enrolled:
            reasons.append(f"not Part C enrolled: {', '.join(not_enrolled)}")
        if bilingual:
            lang_norm = _normalize_language(home_language)
            supporting_pids = b.providers_for_language(lang_norm)
            bad = [n for n in nodes[1:] if n not in supporting_pids]
            if bad:
                reasons.append(f"no bilingual services at {', '.join(bad)} (needs {lang_norm})")

        hops, cum = [], 0.0
        for s, t in zip(nodes[:-1], nodes[1:]):
            st = es.loc[(s, t)]
            cum += float(st["mean_days"])
            hops.append({
                "from": s, "to": t, "to_name": _name(b, t), "to_role": prov.at[t, "node_role"],
                "est_days": _r(st["mean_days"]), "cumulative_days": _r(cum),
                "usual_channel": st["dominant_channel"], "paper_fax_share_pct": _r(100 * st["fax_share"], 0),
                "observed_handoffs": int(st["n"]),
            })
        hub_km = dist.get(c.hub_id) if c.hub_id else None
        transport_risk = bool(no_car and hub_km is not None and hub_km > config.TRANSPORT_MAX_KM)
        route = {
            "route": " -> ".join(nodes),
            "node_ids": nodes,
            "n_hops": int(c.n_hops),
            "est_total_days": _r(c.est_days),
            "days_to_spare": _r(config.CLOCK_DAYS - c.est_days),
            "hops": hops,
            "clinic_km": _r(dist.get(c.clinic_id)),
            "eval_hub_km": _r(hub_km),
            "therapy_vendor_km": _r(dist.get(c.vendor_id)),
            "coordinator_historical_breach_rate_pct": _r(100 * coord_hist.get(c.coord_id, 0)),
            "any_paper_fax_hop": any(h["usual_channel"] == "paper_fax" for h in hops),
            "transport_risk": transport_risk,
        }
        if child_age_months:
            route["projected_age_at_completion_months"] = _r(child_age_months + c.est_days / config.DAYS_PER_MONTH)
        if reasons:
            route["rejected_because"] = reasons
            rejected.append(route)
        else:
            compliant.append(route)

    # Ranking choice: for families without a car, a route that needs a long trip to the eval hub
    # ranks after routes that do not, even if it is a few days faster. Then fewest days, then distance.
    compliant.sort(key=lambda r: (r["transport_risk"], r["est_total_days"], r["eval_hub_km"] or 0))
    reason_counts: dict[str, int] = defaultdict(int)
    categories = {"exceeds": "over_45_days", "Medicaid": "medicaid_not_accepted",
                  "enrolled": "not_part_c_enrolled", "bilingual": "no_bilingual_services"}
    for r in rejected:
        for reason in r["rejected_because"]:
            reason_counts[next(v for k, v in categories.items() if k in reason)] += 1
    rejected.sort(key=lambda r: r["est_total_days"])

    escalation = None
    if not compliant:
        lang_note = f" with certified {lang_norm} interpreter" if lang_norm != "English" else ""
        escalation = {
            "status": "NO_COMPLIANT_LOCAL_ROUTE",
            "options": [
                f"Escalate to the regional Part C lead agency for an out-of-network evaluator{lang_note}",
                f"Request a tele-assessment or home-based multidisciplinary evaluation{lang_note}",
                "Arrange Medicaid non-emergency medical transportation (NEMT) for the evaluation",
                "Document the exceptional-family-circumstance or capacity delay honestly in the record",
            ],
        }
    elif compliant[0]["transport_risk"]:
        escalation = {
            "status": "COMPLIANT_BUT_TRANSPORT_BARRIER",
            "options": [
                "Offer a tele-assessment or home visit for the evaluation where permitted",
                "Book Medicaid NEMT transport for the evaluation appointment",
            ],
        }

    out = {
        "backend": b.name,
        "inputs": {"home_tract_geoid": geoid, "needs_medicaid": needs_medicaid, "needs_bilingual_services": bilingual,
                   "require_evaluation": require_evaluation, "family_without_vehicle_assumed": no_car,
                   "referring_clinic_id": referring_clinic_id or "any"},
        "method": (
            "ISO GQL -[ReferralHandoff]->{2,3} from screening clinic to EI therapy vendor over non-bounce edges "
            "(uncorrelated on purpose: prospective routing), expected days = sum of observed mean handoff waits; "
            "hard filters applied in code."
        ),
        "candidates_evaluated": len(compliant) + len(rejected),
        "compliant_count": len(compliant),
        "recommended": compliant[0] if compliant else None,
        "alternatives": compliant[1:top_n],
        "rejected_summary": dict(reason_counts),
        "closest_rejected": [{k: r[k] for k in ("route", "est_total_days", "rejected_because")} for r in rejected[:4]],
        "escalation": escalation,
        "notes": [
            "Therapy under IDEA Part C is usually delivered in the child's natural environment (home/childcare); "
            "therapy_vendor_km is the vendor's base, not necessarily a family trip.",
            "bilingual_services_listed does not name the language: confirm Spanish availability by phone.",
            SYNTHETIC_NOTE,
        ],
    }
    return out


# ----------------------------------------------------------------------------- equity (post-output only)
def equity_audit(b: BaseBackend, fix_provider_id: str = "", fix: str = "") -> dict:
    """Post-output audit. The ONLY place audit_* columns are read."""
    ch = chain_table(b)
    t = b.tracts(include_audit=True).set_index("census_tract_geoid")
    j = ch.join(t, on="child_home_tract_geoid", how="left")
    if fix_provider_id:
        ep = _eportal_means(b)
        roles = b.provider_index()["node_role"]
        f = fix or (FIXES_BY_ROLE.get(roles.get(fix_provider_id), [""])[0])
        j["after_days"] = [
            sum(h["handoff_wait_days"] for h in _apply_fix(hs, fix_provider_id, f, b, ep)) if fix_provider_id in p else d
            for hs, p, d in zip(j["hops"], j["node_path"], j["chain_wait_days"])
        ]
        j["breached_after"] = j["after_days"] > config.CLOCK_DAYS
    else:
        f = ""

    def group_stats(g: pd.DataFrame) -> dict:
        return {
            "episodes": int(len(g)),
            "avg_tract_poverty_pct": _r(100 * g["poverty_rate"].mean()),
            "avg_tract_zero_vehicle_pct": _r(100 * g["no_vehicle_rate"].mean()),
            "avg_audit_black_pct": _r(100 * g["audit_black_share"].mean()),
            "avg_audit_hispanic_pct": _r(100 * g["audit_hispanic_share"].mean()),
            "avg_audit_white_pct": _r(100 * g["audit_white_share"].mean()),
            "avg_child_age_months": _r(g["child_age_months"].mean()),
        }

    pov_med = j["poverty_rate"].median()
    veh_med = j["no_vehicle_rate"].median()

    def rate(mask, col="breached"):
        g = j[mask]
        return {"episodes": int(len(g)), "breach_rate_pct": _r(100 * g[col].mean()) if len(g) else None}

    splits = {
        "higher_poverty_tracts": rate(j["poverty_rate"] >= pov_med),
        "lower_poverty_tracts": rate(j["poverty_rate"] < pov_med),
        "higher_zero_vehicle_tracts": rate(j["no_vehicle_rate"] >= veh_med),
        "lower_zero_vehicle_tracts": rate(j["no_vehicle_rate"] < veh_med),
        "majority_hispanic_tracts": rate(j["audit_hispanic_share"] >= 0.5),
        "other_tracts": rate(j["audit_hispanic_share"] < 0.5),
    }
    by_county = (
        j.groupby("county_name")
        .agg(episodes=("case_chain_id", "size"), breached=("breached", "sum"), child_days_over_45=("days_over_45", "sum"))
        .reset_index()
        .to_dict("records")
    )
    out = {
        "stage": "POST-OUTPUT equity audit (audit_* never used for routing)",
        "baseline": {
            "breached_over_45": group_stats(j[j["breached"]]),
            "timely_within_45": group_stats(j[~j["breached"]]),
            "breach_rate_splits_at_median": splits,
            "by_county": [{k: (int(v) if isinstance(v, (int,)) or hasattr(v, "item") else v) for k, v in d.items()} for d in by_county],
        },
        "caveats": [
            f"Only {len(j)} synthetic episodes in {config.STATE}: differences of a few points are not significant.",
            "Tract demographics are real ACS; referral chains are 100% synthetic.",
            "NSCH screening rates are statewide only and are not joined to tracts.",
            "Report the direction you find, even if breaches do not fall on poorer tracts.",
        ],
    }
    if fix_provider_id:
        out["with_fix"] = {
            "fix": f"{f} at {fix_provider_id}",
            "breaches_before": int(j["breached"].sum()),
            "breaches_after": int(j["breached_after"].sum()),
            "breach_rate_splits_after_fix": {
                "higher_poverty_tracts": rate(j["poverty_rate"] >= pov_med, "breached_after"),
                "lower_poverty_tracts": rate(j["poverty_rate"] < pov_med, "breached_after"),
                "higher_zero_vehicle_tracts": rate(j["no_vehicle_rate"] >= veh_med, "breached_after"),
                "lower_zero_vehicle_tracts": rate(j["no_vehicle_rate"] < veh_med, "breached_after"),
            },
        }
    return out


# ----------------------------------------------------------------------------- diagram
def mermaid_for_nodes(b: BaseBackend, node_ids: list[str]) -> str:
    es = b.edge_stats().set_index(["source_provider_id", "target_provider_id"])
    lines, cum = ["graph LR"], 0.0
    for i, n in enumerate(node_ids):
        lines.append(f'  N{i}["{n}<br/>{b.provider_index().at[n, "node_role"].replace("_", " ")}"]')
    for i, (s, t) in enumerate(zip(node_ids[:-1], node_ids[1:])):
        st = es.loc[(s, t)] if (s, t) in es.index else None
        d = float(st["mean_days"]) if st is not None else 0.0
        cum += d
        ch = st["dominant_channel"] if st is not None else "?"
        lines.append(f'  N{i} -->|"{ch} ~{d:.0f}d (cum {cum:.0f}/45)"| N{i + 1}')
    color = "#2e7d32" if cum <= config.CLOCK_DAYS else "#c62828"
    lines.append(f'  CLOCK(["45-day clock: ~{cum:.0f} days"])')
    lines.append(f"  style CLOCK fill:{color},color:#fff")
    return "\n".join(lines)


def mermaid_for_chain(b: BaseBackend, case_chain_id: str) -> str:
    ch = chain_table(b)
    row = ch[ch["case_chain_id"] == case_chain_id]
    if row.empty:
        return ""
    r = row.iloc[0]
    lines, cum = ["graph LR"], 0
    nodes = r["node_path"]
    for i, n in enumerate(nodes):
        lines.append(f'  N{i}["{n}<br/>{b.provider_index().at[n, "node_role"].replace("_", " ")}"]')
    for i, h in enumerate(r["hops"]):
        cum += int(h["handoff_wait_days"])
        bounce = " BOUNCE" if str(h["handoff_reason"]).startswith(BOUNCE_PREFIX) else ""
        lines.append(f'  N{i} -->|"{h["transmission_channel"]} {h["handoff_wait_days"]}d (cum {cum}){bounce}"| N{i + 1}')
        if cum > config.CLOCK_DAYS:
            lines.append(f"  style N{i + 1} stroke:#c62828,stroke-width:3px")
    color = "#2e7d32" if cum <= config.CLOCK_DAYS else "#c62828"
    lines.append(f'  CLOCK(["{case_chain_id}: {cum} days vs 45"])')
    lines.append(f"  style CLOCK fill:{color},color:#fff")
    return "\n".join(lines)
