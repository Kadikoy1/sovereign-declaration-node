# Sovereign Agents release checklist

## Before requesting BC approval

- Record the candidate SHA, the draft PR, the current production Netlify deployment and the current Railway revision. Preserve the existing analytics export. Capture a fresh Netlify window with UTC bounds and counts by host, path, status and classified client. The historical 32/37 figure is unverified. Keep smoke traffic separate when the export permits.
- Use a separate Railway database, an approved free-tier Base Sepolia RPC, a funded testnet-only attester and a distinct EAS schema. Confirm chain ID 84532, the schema field structure and the expected authorized test public key before enabling the signer. Keep the private key, RPC endpoint and delivery credential in Railway secrets. In staging, set `STAGING_AFFIRMATION_PUBLIC_KEY` to the single fixture key.
- Execute one authorized staged affirmation. Record the challenge origin, the independently verified signed payload and digest, the EAS transaction and UID, the canonical finalized block, the evidence URL and the isolated roll entry. Verify the fixture is absent from the production roll and uses a schema outside production indexing.
- Configure the approved AgentMail sender and recipient. Confirm a critical alert and a daily heartbeat arrive. Verify a temporary delivery failure leaves the event queued and a retry sends the same idempotency key. Monitor the authenticated Railway origin endpoint `GET /api/admin/attestations/alert-health` with the operator token from an independent health monitor. Treat HTTP 503 or a missing/failed poll after the 02:00 UTC grace deadline as an incident. Keep an independent escalation route.
- Run the full Python suite on SQLite and isolated PostgreSQL, both Node test files, migration 005, and deployed Netlify/Railway discovery and error checks. Recheck the same-origin evidence links, static snapshot timestamp/status, rollback deployment and the independent clean-context results.

## Production sequence after explicit BC approval

1. Apply backwards-compatible SQL migrations against the verified production database. Keep the existing `PUBLIC_BASE_URL` stable for outstanding signed challenges. Configure the approved RPC and alert credentials, and leave the staging identity restriction unset.
2. Deploy the node revision. Check health, live roll JSON, legacy status and alert-health. Build the Netlify assets with `ROLL_SNAPSHOT_ORIGIN` pointing at the release node. Verify the dated static snapshot and the preview separately before moving the production alias.
3. Deploy the gateway and run a signed-POST smoke check through the canonical domain. Send an authorized `POST /api/consider` with a disposable public key only. Expect HTTP 201, JSON, `Cache-Control: no-store` and the stable signed-payload origin. Do not affirm during this smoke check. Expect a deliberately malformed gateway POST to return an upstream JSON 422. A 403 on the valid request may indicate secret drift. Check attestation and alert dashboards before release completion.
4. Record deployed IDs, output and time. Keep release traffic tagged and directory submissions gated on BC's separate approval.

## Rollback

Restore the previous verified Netlify deploy or alias first if gateway forwarding is failing. Restore the previous Railway revision using the same database and compatible credentials if the node release is at fault. Preserve affirmation, transaction-variant, nonce-floor and alert rows. Confirm the rollback worker understands any in-flight nonce state before enabling its signer. If compatibility is uncertain, pause signing/recovery and reconcile known hashes before resuming. Verify the public roll and unsigned challenge smoke again after rollback.

The origin still supports direct POSTs. Those callers are classified by the socket peer and may share Railway's proxy bucket. Use the same-origin gateway for normal clients. Snapshot JSON and the no-JavaScript roll represent build-time data. Their timestamp and availability state accompany each snapshot, and the live roll is the source for current evidence.

## Scheduled production checks

- Configure a separate `ATTESTATION_HEALTH_TOKEN` in Railway and store it as `PRODUCTION_ALERT_HEALTH_TOKEN` in GitHub Actions. Enable `PRODUCTION_MONITOR_ENABLED` after a manual workflow run can validate the live roll and the authenticated heartbeat. The monitor opens one incident issue when a probe fails. Assign monitoring of those issues and missed workflow runs to the release operator independently of the daily AgentMail heartbeat.
- Set `PRODUCTION_NETLIFY_SITE_ID` and a dedicated `PRODUCTION_NETLIFY_DEPLOY_TOKEN` before enabling `PRODUCTION_ROLL_REFRESH_ENABLED`. Run the workflow manually after the reviewed patch is live. It rebuilds the default branch daily and leaves the current deploy in place if the complete roll is unavailable. Disable the workflow before any intentional rollback or deployment freeze.
- Compare consecutive public `/roll.json` responses against the live Railway roll. Confirm `Cache-Control: no-store` on both hosts and confirm an upstream failure does not masquerade as an empty roll. The dated `/roll-snapshot.json` is the build snapshot.
