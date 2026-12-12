-- Existing deployments may already have the broadcast table from create_all.
CREATE TABLE IF NOT EXISTS attestation_broadcasts (
  affirmation_id varchar(36) PRIMARY KEY REFERENCES attestations(affirmation_id),
  raw_transaction text NOT NULL
);
CREATE TABLE IF NOT EXISTS attester_lanes (
  chain_id bigint NOT NULL,
  sender varchar(42) NOT NULL,
  affirmation_id varchar(36) REFERENCES attestations(affirmation_id),
  nonce bigint,
  next_nonce bigint,
  PRIMARY KEY (chain_id, sender)
);
CREATE TABLE IF NOT EXISTS attestation_transactions (
  transaction_hash varchar(66) PRIMARY KEY,
  affirmation_id varchar(36) NOT NULL REFERENCES attestations(affirmation_id),
  chain_id bigint NOT NULL,
  sender varchar(42) NOT NULL,
  nonce bigint NOT NULL,
  raw_transaction text NOT NULL,
  created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_attestation_transactions_affirmation_id
  ON attestation_transactions(affirmation_id);
