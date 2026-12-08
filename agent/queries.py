"""BigQuery SQL and ISO GQL statements.

GQL rules followed here (notebook Section 13):
  * BigQuery Graph speaks ISO/IEC 39075 GQL, not Cypher.
  * Historical episodes correlate case_chain_id across every hop of the
    variable-length pattern, otherwise Child A's inbound handoff gets stitched to
    Child B's outbound handoff through the same coordinator.
  * Prospective routing deliberately drops that correlation: it asks which
    handoff edges *could* be chained for a new child.
  * No HAVING inside GRAPH blocks: use LET + FILTER, or aggregate in RETURN.
"""

from __future__ import annotations

import re

from . import config

if not re.fullmatch(r"[A-Z]{2}", config.STATE):
    raise ValueError(f"A4I_STATE must be a 2-letter state code, got {config.STATE!r}")


def _q(sql: str) -> str:
    # {ST} is the validated 2-letter state: the dataset may hold more than one state,
    # so every query is filtered to A4I_STATE (the local backend filters the same way).
    return sql.replace("{GRAPH}", config.GRAPH).replace("{DS}", config.DATASET).replace("{ST}", config.STATE)


CREATE_GRAPH_DDL = _q(
    """
CREATE OR REPLACE PROPERTY GRAPH {GRAPH}
  NODE TABLES (
    {DS}.pediatric_and_ei_provider_directory AS CareNode
      KEY (provider_id)
      LABEL CareNode
      PROPERTIES ALL COLUMNS EXCEPT (provider_geom)
  )
  EDGE TABLES (
    {DS}.deidentified_part_c_referral_logs AS ReferralHandoff
      KEY (referral_event_id)
      SOURCE KEY (source_provider_id) REFERENCES CareNode (provider_id)
      DESTINATION KEY (target_provider_id) REFERENCES CareNode (provider_id)
      LABEL ReferralHandoff
      PROPERTIES ALL COLUMNS
  )
"""
)


def traced_chains_gql(min_hops: int, max_hops: int) -> str:
    """Historical referral episodes, -{min,max}-> hops, correlated on case_chain_id.

    A 4-hop chain also contains a 3-hop prefix that matches; callers keep the
    longest match per chain_id.
    """
    min_hops, max_hops = int(min_hops), int(max_hops)
    return (
        _q(
            """
GRAPH {GRAPH}
MATCH (origin:CareNode {node_role: 'Screening_Pediatric_Clinic'})
      -[hops:ReferralHandoff]->{__MIN__,__MAX__}
      (terminal:CareNode)
WHERE origin.state_code = '{ST}'
  AND (SELECT COUNT(DISTINCT h.case_chain_id) FROM UNNEST(hops) AS h) = 1
  AND hops[OFFSET(0)].hop_sequence = 1
LET chain_id = hops[OFFSET(0)].case_chain_id,
    total_hops = ARRAY_LENGTH(hops),
    chain_wait_days = (SELECT SUM(h.handoff_wait_days) FROM UNNEST(hops) AS h),
    fax_hops = (SELECT COUNTIF(h.transmission_channel = 'paper_fax') FROM UNNEST(hops) AS h),
    bounce_hops = (SELECT COUNTIF(STARTS_WITH(h.handoff_reason, 'Re-Referral')) FROM UNNEST(hops) AS h)
RETURN
  chain_id AS case_chain_id,
  origin.provider_id AS origin_id,
  terminal.provider_id AS terminal_id,
  total_hops,
  chain_wait_days,
  fax_hops,
  bounce_hops
"""
        )
        .replace("__MIN__", str(min_hops))
        .replace("__MAX__", str(max_hops))
    )


def candidate_paths_gql(max_hops: int = 3) -> str:
    """Prospective Clinic -> Coordinator -> (Eval Hub ->) Therapy Vendor paths.

    Uncorrelated on purpose (a new child is not on any historical chain), bounce
    edges excluded. AVG over every combination of parallel handoffs equals the
    sum of per-edge mean waits, i.e. the expected cumulative days.
    """
    max_hops = int(max_hops)
    return _q(
        """
GRAPH {GRAPH}
MATCH (clinic:CareNode {node_role: 'Screening_Pediatric_Clinic'})
      -[hops:ReferralHandoff]->{2,__MAX__}
      (vendor:CareNode {node_role: 'EI_Therapy_Vendor'})
WHERE clinic.state_code = '{ST}'
  AND (SELECT COUNTIF(STARTS_WITH(h.handoff_reason, 'Re-Referral')) FROM UNNEST(hops) AS h) = 0
LET n_hops = ARRAY_LENGTH(hops),
    coord_id = hops[OFFSET(0)].target_provider_id,
    hub_id = IF(ARRAY_LENGTH(hops) = 3, hops[SAFE_OFFSET(1)].target_provider_id, CAST(NULL AS STRING)),
    path_days = (SELECT SUM(h.handoff_wait_days) FROM UNNEST(hops) AS h)
RETURN
  clinic.provider_id AS clinic_id,
  coord_id,
  hub_id,
  vendor.provider_id AS vendor_id,
  n_hops,
  AVG(path_days) AS est_days,
  COUNT(*) AS observed_combinations
"""
    ).replace("__MAX__", str(max_hops))


PROVIDERS_SQL = _q(
    """
SELECT provider_id, state_code, county_fips, county_name, city, census_tract_geoid,
       synthetic_organization_name, node_role, specialty_description,
       part_c_vendor_enrolled, accepts_medicaid, bilingual_services_listed,
       monthly_slot_capacity, active_waitlist_count, median_internal_wait_days,
       latitude, longitude, data_provenance
FROM {DS}.pediatric_and_ei_provider_directory
WHERE state_code = '{ST}'
"""
)

HANDOFFS_SQL = _q(
    """
SELECT referral_event_id, case_chain_id, hop_sequence, child_home_tract_geoid,
       child_age_months, concern_domain, source_provider_id, target_provider_id,
       receiving_agency_id, handoff_reason, transmission_channel, handoff_wait_days,
       dropoff_rate_pct
FROM {DS}.deidentified_part_c_referral_logs
WHERE state_code = '{ST}'
"""
)

# Routing-safe tract columns. audit_* and limited_english_rate (all 0.0 trap) are
# deliberately absent.
TRACT_ROUTING_COLUMNS = [
    "census_tract_geoid",
    "state_code",
    "county_fips",
    "county_name",
    "children_under_5_count",
    "median_household_income",
    "poverty_rate",
    "no_vehicle_rate",
    "assistance_rate",
    "latitude",
    "longitude",
]
TRACT_AUDIT_COLUMNS = [
    "audit_black_share",
    "audit_hispanic_share",
    "audit_asian_share",
    "audit_indigenous_share",
    "audit_white_share",
]


def tracts_sql(include_audit: bool) -> str:
    cols = TRACT_ROUTING_COLUMNS + (TRACT_AUDIT_COLUMNS if include_audit else [])
    return _q(f"SELECT {', '.join(cols)} FROM {{DS}}.acs_under5_tract_demographics WHERE state_code = '{{ST}}'")


AGENCIES_SQL = _q(
    """
SELECT agency_id, served_counties, synthetic_agency_name, reporting_fiscal_year,
       annual_referrals_received, evaluations_completed_count,
       initial_ifsp_within_45_days_count, ifsp_delayed_capacity_count,
       ifsp_delayed_family_count
FROM {DS}.idea_part_c_agency_performance
WHERE state_code = '{ST}'
"""
)

DISTANCES_SQL = _q(
    """
SELECT provider_id,
       ST_DISTANCE(provider_geom, ST_GEOGPOINT(@lon, @lat)) / 1000.0 AS km
FROM {DS}.pediatric_and_ei_provider_directory
WHERE state_code = '{ST}'
"""
)

TRACT_FOR_POINT_SQL = _q(
    """
SELECT census_tract_geoid
FROM {DS}.acs_under5_tract_demographics
WHERE state_code = '{ST}'
  AND ST_CONTAINS(tract_geom, ST_GEOGPOINT(@lon, @lat))
LIMIT 1
"""
)
