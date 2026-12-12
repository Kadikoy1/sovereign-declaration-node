CREATE TABLE IF NOT EXISTS attestation_heartbeats (
  id varchar(32) PRIMARY KEY,
  created_at timestamptz NOT NULL,
  last_attempt timestamptz,
  delivered_at timestamptz
);
