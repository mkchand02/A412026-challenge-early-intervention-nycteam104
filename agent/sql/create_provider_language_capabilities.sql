-- DDL for provider_language_capabilities table
-- Schema definition for CareNode language coverage and bilingual capacity.
CREATE TABLE IF NOT EXISTS  (
  provider_id STRING NOT NULL,
  state_code STRING NOT NULL,
  language STRING NOT NULL,
  proficiency_level STRING,
  service_scope STRING,
  accepts_referrals BOOL,
  notes STRING
);
