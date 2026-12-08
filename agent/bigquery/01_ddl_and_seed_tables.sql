-- Challenge 04: Early Intervention & Developmental Screening Triage (IDEA Part C)
-- Dataset: dds_ei (Department of Developmental Services - Regional Early Start Graph)

CREATE SCHEMA IF NOT EXISTS `dds_ei`
OPTIONS (location = 'US');

-- 1. Neighborhood Demographics (U.S. Census ACS 5-Year + Statewide Part C Screening Rates)
CREATE OR REPLACE TABLE `dds_ei.neighborhood_demographics` (
  geoid STRING NOT NULL,               -- ZCTA / Tract identifier
  neighborhood_name STRING NOT NULL,
  county STRING NOT NULL,
  rural_status STRING NOT NULL,        -- 'RURAL', 'PERI_URBAN', 'URBAN_CORE'
  under5_population INT64 NOT NULL,    -- ACS B01001
  under5_poverty_pct FLOAT64 NOT NULL, -- ACS B17001 (% children <5 below federal poverty line)
  spanish_lep_pct FLOAT64 NOT NULL,    -- ACS C16002 (% Spanish limited-English households)
  zero_vehicle_pct FLOAT64 NOT NULL,   -- ACS B08201 (% households with 0 vehicles)
  part_c_screening_rate_pct FLOAT64 NOT NULL, -- Actual developmental screening rate (<36m)
  state_target_screening_pct FLOAT64 NOT NULL,
  entry_hub_node_id STRING NOT NULL
);

-- 2. Provider & Hub Nodes (Pediatrics, Intake Clearinghouses, Regional EI Evaluators)
CREATE OR REPLACE TABLE `dds_ei.provider_nodes` (
  node_id STRING NOT NULL,
  node_name STRING NOT NULL,
  node_type STRING NOT NULL,           -- 'REFERRING_CLINIC', 'INTAKE_HUB', 'EVALUATOR'
  county STRING NOT NULL,
  served_geoids ARRAY<STRING>,
  flat_dir_accepting BOOL,
  flat_dir_medicaid BOOL,
  flat_dir_spanish BOOL,
  live_queue_wait_days INT64,          -- Actual unacknowledged packet queue days
  eval_turnaround_days INT64,          -- Days from slot to completed evaluation report
  active_backlog_packets INT64,
  accepted_medicaid_mcos ARRAY<STRING>,
  excluded_medicaid_notes STRING,
  bilingual_certified_disciplines ARRAY<STRING>, -- State-certified Spanish clinical evals
  admin_only_spanish BOOL,             -- TRUE = front-desk speaks Spanish, 0 clinical certs
  home_visit_capable BOOL,
  transit_accessible BOOL,
  coordinator_contact_name STRING,     -- "Who to ask when a referral changes at the last minute"
  coordinator_direct_phone STRING,
  coordinator_role_note STRING
);

-- 3. Quarterly Referral Episodes (Child-level 45-day Part C clock outcomes)
CREATE OR REPLACE TABLE `dds_ei.referral_episodes` (
  referral_id STRING NOT NULL,
  geoid STRING NOT NULL,
  child_age_months INT64 NOT NULL,
  home_language STRING NOT NULL,
  medicaid_plan STRING NOT NULL,
  required_disciplines ARRAY<STRING>,
  hop_count INT64 NOT NULL,
  total_days_to_ifsp INT64 NOT NULL,
  breached_45d_mandate BOOL NOT NULL,
  primary_failure_mode STRING
);

-- 4. Multi-Hop Historical Referral Handoffs (Edges exposing 2-to-4-hop bounce loops)
CREATE OR REPLACE TABLE `dds_ei.referral_handoffs` (
  handoff_id STRING NOT NULL,
  referral_id STRING NOT NULL,
  hop_seq INT64 NOT NULL,
  from_node_id STRING NOT NULL,
  to_node_id STRING NOT NULL,
  channel STRING NOT NULL,             -- 'PAPER_FAX', 'MANUAL_FORWARD', 'BOUNCE_RETURN', 'VERIFIED_EDI'
  days_elapsed INT64 NOT NULL,
  hop_status STRING NOT NULL,          -- 'INTAKE_QUEUE_DELAY', 'BACKLOG_STALL', 'BOUNCED_MISSING_MCO', 'BOUNCED_MISSING_SPANISH_CERT', 'COMPLETED_IFSP'
  bounce_reason STRING
);

-- 5. Live Routing Graph Edges (Reachable Neighborhood/Hub -> Hub/Evaluator handoff paths)
CREATE OR REPLACE TABLE `dds_ei.routing_edges` (
  edge_id STRING NOT NULL,
  from_node_id STRING NOT NULL,
  to_node_id STRING NOT NULL,
  handoff_mode STRING NOT NULL,        -- 'PAPER_FAX', 'DIRECT_VERIFIED_EDI', 'HUB_DISPATCH'
  handoff_overhead_days INT64 NOT NULL,
  supports_warm_handoff BOOL NOT NULL
);
