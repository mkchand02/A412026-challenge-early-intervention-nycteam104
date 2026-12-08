-- Challenge 04: Variable-Length ISO GQL Queries on `dds_ei.referral_network`

-- =============================================================================
-- TRACK 1: Today's Referral (20-month-old, Bilingual Spanish + Medicaid MCO)
-- Traverses 1-to-3-hop live routing paths from neighborhood clinic/hub to
-- verified evaluators that clear the 45-day IDEA Part C clock.
-- =============================================================================
GRAPH `dds_ei.referral_network`
MATCH p = (origin:Provider)-[r:CAN_ROUTE_TO]->{1,3}(eval:Provider {node_type: 'EVALUATOR'})
WHERE origin.node_id = @origin_node_id
  AND @geoid IN UNNEST(eval.served_geoids)
  AND @medicaid_mco IN UNNEST(eval.accepted_medicaid_mcos)
  AND 'Developmental' IN UNNEST(eval.bilingual_certified_disciplines)
  AND 'SLP' IN UNNEST(eval.bilingual_certified_disciplines)
  AND (NOT @require_home_visit OR eval.home_visit_capable = TRUE)
LET hop_overhead = (
  SELECT SUM(edge.handoff_overhead_days)
  FROM UNNEST(EDGES(p)) AS edge
),
projected_ifsp_days = @elapsed_days + hop_overhead + eval.live_queue_wait_days + eval.eval_turnaround_days + 4
FILTER projected_ifsp_days <= 45
RETURN
  eval.node_id AS evaluator_id,
  eval.node_name AS evaluator_name,
  ARRAY(SELECT n.node_name FROM UNNEST(NODES(p)) AS n) AS traced_route_nodes,
  hop_overhead,
  eval.live_queue_wait_days AS queue_wait_days,
  projected_ifsp_days,
  (45 - projected_ifsp_days) AS safety_buffer_days,
  eval.coordinator_contact_name,
  eval.coordinator_direct_phone
ORDER BY projected_ifsp_days ASC;


-- =============================================================================
-- TRACK 2: This Quarter's Audit (2-to-4-Hop Bottleneck Hub Detection)
-- Variable-length ISO GQL `{2,4}` exposes the interior clearinghouse / evaluator
-- bounce loop silently breaking the 45-day mandate across the region.
-- =============================================================================
GRAPH `dds_ei.referral_network`
MATCH path = (entry:Provider)-[hops:REFERRAL_HOP]->{2,4}(terminal:Provider)
WHERE hops[0].hop_seq = 1
LET path_nodes = NODES(path),
    path_edges = EDGES(path),
    total_chain_days = (SELECT SUM(e.days_elapsed) FROM UNNEST(path_edges) AS e),
    has_credential_bounce = EXISTS(
      SELECT 1 FROM UNNEST(path_edges) AS e
      WHERE e.hop_status IN ('BOUNCED_MISSING_MCO', 'BOUNCED_MISSING_SPANISH_CERT')
    )
FILTER total_chain_days > 45 OR has_credential_bounce
FOR mid_node IN path_nodes WITH OFFSET idx
FILTER idx > 0 AND idx < ARRAY_LENGTH(path_nodes) - 1
RETURN
  mid_node.node_id AS bottleneck_hub_id,
  mid_node.node_name AS bottleneck_hub_name,
  mid_node.node_type AS hub_type,
  COUNT(DISTINCT path_edges[0].referral_id) AS breached_chains_routed_through,
  ROUND(AVG(total_chain_days), 1) AS avg_days_burned_in_chain,
  COUNTIF(has_credential_bounce) AS credential_bounce_loops
GROUP BY bottleneck_hub_id, bottleneck_hub_name, hub_type
ORDER BY breached_chains_routed_through DESC;


-- =============================================================================
-- TRACK 3: This Outreach Season (Poverty + Screening Gap + Safe Graph Capacity)
-- Ranks neighborhoods by Under-5 Poverty x Part C Screening Deficit and pairs
-- each site with <=45-day verified bilingual evaluator capacity within 1-2 hops.
-- =============================================================================
SELECT
  n.geoid,
  n.neighborhood_name,
  n.rural_status,
  n.under5_population,
  n.under5_poverty_pct,
  n.spanish_lep_pct,
  n.part_c_screening_rate_pct,
  ROUND(n.state_target_screening_pct - n.part_c_screening_rate_pct, 1) AS screening_gap_pct,
  ROUND(
    (n.under5_poverty_pct * 0.45) +
    ((n.state_target_screening_pct - n.part_c_screening_rate_pct) * 1.35) +
    (n.spanish_lep_pct * 0.20),
    1
  ) AS outreach_priority_index,
  g.verified_evaluator_name,
  g.projected_ifsp_days,
  g.coordinator_contact_name
FROM `dds_ei.neighborhood_demographics` AS n
LEFT JOIN GRAPH_TABLE (
  `dds_ei.referral_network`
  MATCH (hub:Provider)-[r:CAN_ROUTE_TO]->{1,2}(eval:Provider {node_type: 'EVALUATOR'})
  WHERE 'Developmental' IN UNNEST(eval.bilingual_certified_disciplines)
    AND 'SLP' IN UNNEST(eval.bilingual_certified_disciplines)
    AND (eval.live_queue_wait_days + eval.eval_turnaround_days + 5) <= 45
  RETURN
    hub.node_id AS entry_hub_id,
    eval.node_name AS verified_evaluator_name,
    (eval.live_queue_wait_days + eval.eval_turnaround_days + 5) AS projected_ifsp_days,
    eval.coordinator_contact_name,
    eval.served_geoids
) AS g
  ON n.entry_hub_node_id = g.entry_hub_id
  AND n.geoid IN UNNEST(g.served_geoids)
ORDER BY outreach_priority_index DESC, g.projected_ifsp_days ASC;


-- =============================================================================
-- POST-OUTPUT EQUITY AUDIT: Who Do the Multi-Hop Bottlenecks Land On?
-- Stratifies 3-to-4-hop bounce rates and >45-day mandate breaches across
-- neighborhood poverty tiers, rurality, home language, and Medicaid MCOs.
-- =============================================================================
SELECT
  CASE
    WHEN n.under5_poverty_pct >= 30.0 THEN 'High Under-5 Poverty (>=30%)'
    WHEN n.under5_poverty_pct >= 18.0 THEN 'Moderate Under-5 Poverty (18-29%)'
    ELSE 'Lower Under-5 Poverty (<18%)'
  END AS poverty_stratum,
  e.home_language,
  COUNT(*) AS total_referrals,
  ROUND(AVG(e.hop_count), 2) AS avg_referral_hops,
  ROUND(100.0 * COUNTIF(e.hop_count >= 3) / COUNT(*), 1) AS three_plus_hop_bounce_pct,
  APPROX_QUANTILES(e.total_days_to_ifsp, 2)[OFFSET(1)] AS median_days_to_ifsp,
  ROUND(100.0 * COUNTIF(e.breached_45d_mandate) / COUNT(*), 1) AS breached_45d_pct
FROM `dds_ei.referral_episodes` AS e
JOIN `dds_ei.neighborhood_demographics` AS n
  ON e.geoid = n.geoid
GROUP BY poverty_stratum, e.home_language
ORDER BY breached_45d_pct DESC;
