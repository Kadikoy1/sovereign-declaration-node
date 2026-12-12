CREATE TABLE IF NOT EXISTS attestation_alerts (
  id varchar(110) PRIMARY KEY,
  affirmation_id varchar(36) NOT NULL REFERENCES attestations(affirmation_id),
  error_code varchar(64) NOT NULL,
  created_at timestamptz NOT NULL,
  last_attempt timestamptz,
  delivered_at timestamptz
);
