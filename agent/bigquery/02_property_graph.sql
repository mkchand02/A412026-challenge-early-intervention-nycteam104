-- Challenge 04 Required Differentiator: BigQuery Property Graph
-- Models multi-hop referral chains, re-referral bounce loops, and live routing edges.

CREATE OR REPLACE PROPERTY GRAPH `dds_ei.referral_network`
  NODE TABLES (
    `dds_ei.provider_nodes`
      KEY (node_id)
      LABEL Provider
      PROPERTIES (
        node_id,
        node_name,
        node_type,
        county,
        served_geoids,
        flat_dir_accepting,
        flat_dir_medicaid,
        flat_dir_spanish,
        live_queue_wait_days,
        eval_turnaround_days,
        active_backlog_packets,
        accepted_medicaid_mcos,
        excluded_medicaid_notes,
        bilingual_certified_disciplines,
        admin_only_spanish,
        home_visit_capable,
        transit_accessible,
        coordinator_contact_name,
        coordinator_direct_phone,
        coordinator_role_note
      ),
    `dds_ei.neighborhood_demographics`
      KEY (geoid)
      LABEL Neighborhood
      PROPERTIES (
        geoid,
        neighborhood_name,
        county,
        rural_status,
        under5_population,
        under5_poverty_pct,
        spanish_lep_pct,
        zero_vehicle_pct,
        part_c_screening_rate_pct,
        state_target_screening_pct,
        entry_hub_node_id
      )
  )
  EDGE TABLES (
    `dds_ei.referral_handoffs`
      KEY (handoff_id)
      SOURCE KEY (from_node_id) REFERENCES `provider_nodes` (node_id)
      DESTINATION KEY (to_node_id) REFERENCES `provider_nodes` (node_id)
      LABEL REFERRAL_HOP
      PROPERTIES (
        handoff_id,
        referral_id,
        hop_seq,
        channel,
        days_elapsed,
        hop_status,
        bounce_reason
      ),
    `dds_ei.routing_edges`
      KEY (edge_id)
      SOURCE KEY (from_node_id) REFERENCES `provider_nodes` (node_id)
      DESTINATION KEY (to_node_id) REFERENCES `provider_nodes` (node_id)
      LABEL CAN_ROUTE_TO
      PROPERTIES (
        edge_id,
        handoff_mode,
        handoff_overhead_days,
        supports_warm_handoff
      )
  );
