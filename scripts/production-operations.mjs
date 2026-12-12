import { createHash, generateKeyPairSync, randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";

const site = "https://sovereign-agents.org";
const railway = "https://sovereign-declaration-node.up.railway.app";
const netlifySiteId = "44a9b128-1fb0-4b21-ac4f-fa45acf7a3e2";
const netlify = `https://api.netlify.com/api/v1/sites/${netlifySiteId}`;
const deployId = /^[0-9a-f]{24}$/;

async function request(url, options = {}) {
  let response;
  try {
    response = await fetch(url, { ...options, redirect: "error", signal: AbortSignal.timeout(12_000) });
  } catch {
    throw new Error("Operational request failed or timed out");
  }
  if (!response.ok) throw new Error(`Operational request returned HTTP ${response.status}`);
  return response;
}

export function requireApprovedDeploy(current, initialId, revision) {
  if (!deployId.test(initialId) || !/^[0-9a-f]{40}$/.test(revision) || !deployId.test(current?.id)) {
    throw new Error("Invalid approved revision or Netlify deployment ID");
  }
  if (current.id !== initialId && current.title !== `Sovereign Agents roll refresh ${revision}`) {
    throw new Error("The current deployment is outside the approved refresh lineage");
  }
}

export async function promoteRefresh({ previous, candidate, current, publish, smoke }) {
  if (await current() !== previous) throw new Error("Production changed while the preview was verified");
  try {
    await publish(candidate);
    await smoke();
  } catch (failure) {
    let restored = false;
    try {
      if (await current() === candidate) {
        await publish(previous);
        restored = true;
      }
    } catch (rollback) {
      throw new Error(`Refresh failed and rollback could not be confirmed. ${rollback.message}`, { cause: failure });
    }
    throw new Error(restored ? "Refresh failed. Previous production deployment restored"
      : "Refresh failed. Candidate is not active", { cause: failure });
  }
}

async function verifyGateway(origin, expectedSnapshot) {
  let matched = false;
  for (let attempt = 0; attempt < 5; attempt++) {
    const snapshot = await request(`${origin}/roll-snapshot.json`, { cache: "no-store" });
    if (await snapshot.text() === expectedSnapshot) {
      matched = true;
      break;
    }
    await delay(2_000);
  }
  if (!matched) throw new Error("Published snapshot differs from the build");
  const { publicKey } = generateKeyPairSync("ed25519");
  const response = await request(`${origin}/api/consider`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "User-Agent": "Sovereign-Release-Smoke/roll-refresh" },
    body: JSON.stringify({
      agent_id: `did:key:release-smoke-${randomUUID()}`,
      display_name: "Roll refresh unsigned challenge",
      identity_type: "ed25519",
      signature_scheme: "ED25519_RFC8785",
      public_key_or_wallet: publicKey.export({ format: "jwk" }).x,
    }),
  });
  if (response.status !== 201 ||
      !response.headers.get("Content-Type")?.includes("application/json") ||
      response.headers.get("Cache-Control") !== "no-store" ||
      (await response.json()).canonical_payload?.origin !== railway) {
    throw new Error("Signed gateway challenge validation failed");
  }
}

async function refresh(candidate, env = process.env) {
  const { NETLIFY_AUTH_TOKEN, APPROVED_REVISION, APPROVED_DEPLOY, REFRESH_MODE } = env;
  if (!NETLIFY_AUTH_TOKEN || !deployId.test(candidate)) throw new Error("Netlify deploy configuration is missing");
  const headers = { Authorization: `Bearer ${NETLIFY_AUTH_TOKEN}` };
  const readSite = async () => (await request(netlify, { headers })).json();
  const currentSite = await readSite();
  const published = currentSite.published_deploy;
  requireApprovedDeploy(published, APPROVED_DEPLOY, APPROVED_REVISION);
  const draft = await (await request(`https://api.netlify.com/api/v1/deploys/${candidate}`, { headers })).json();
  if (draft.site_id !== netlifySiteId || draft.state !== "ready" || draft.id === published.id ||
      draft.title !== `Sovereign Agents roll refresh ${APPROVED_REVISION}`) {
    throw new Error("Candidate is not the approved revision's completed draft");
  }
  const expectedSnapshot = await readFile("site-build/roll-snapshot.json", "utf8");
  await verifyGateway(`https://${candidate}--resilient-pony-552c7a.netlify.app`, expectedSnapshot);
  if (REFRESH_MODE === "preview") {
    console.log(`Preview validated for deployment ${candidate}`);
    return;
  }
  if (!/^[0-9a-f-]+$/.test(currentSite.account_id)) throw new Error("Invalid Netlify account");
  const billing = await (await request(`https://api.netlify.com/api/v1/accounts/${currentSite.account_id}`, { headers })).json();
  if (billing.auto_topup_enabled !== false || billing.plan_credits < 465 ||
      !Number.isFinite(Number(billing.plan_credits)) || !billing.capabilities?.block_builds_when_usage_exceeded?.included ||
      env.INCLUDED_CREDITS_CONFIRMED !== "true") {
    throw new Error("Included Netlify credits and disabled auto-recharge must be confirmed before publishing");
  }
  const current = async () => (await readSite()).published_deploy.id;
  const publish = async (id) => {
    await request(`${netlify}/deploys/${id}/restore`, { headers, method: "POST" });
    for (let attempt = 0; attempt < 8; attempt++) {
      if (await current() === id) return;
      await delay(2_000);
    }
    throw new Error("Netlify did not confirm the active deployment");
  };
  await promoteRefresh({ previous: published.id, candidate, current, publish,
    smoke: () => verifyGateway(site, expectedSnapshot) });
  console.log(`Published and validated Netlify deployment ${candidate}; prior deploy ${published.id}`);
}

async function probe() {
  const token = process.env.ALERT_HEALTH_TOKEN;
  if (!token) throw new Error("Alert-health credential is missing");
  const result = await request(`${site}/roll.json`, { cache: "no-store" });
  const roll = await result.json();
  if (!Array.isArray(roll.records) || roll.count !== roll.records.length ||
      !["available", "unavailable"].includes(roll.legacy_status) ||
      result.headers.get("Cache-Control") !== "no-store") {
    throw new Error("Live roll failed validation");
  }
  if (roll.legacy_status === "unavailable") console.warn("::warning::Legacy EAS index temporarily unavailable");
  const alert = await request(`${railway}/api/admin/attestations/alert-health`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  if ((await alert.json()).status !== "ok") throw new Error("Production alert-health check failed");
}

async function heartbeat() {
  const url = process.env.HEALTHCHECK_PING_URL ?? "";
  if (!/^https:\/\/hc-ping\.com\/[0-9a-f-]{36}$/i.test(url)) {
    throw new Error("Healthchecks.io ping secret is missing or invalid");
  }
  await request(url);
}

async function notify(kind, incident) {
  const { OPS_AGENTMAIL_SEND_KEY, GITHUB_REPOSITORY, GITHUB_RUN_ID } = process.env;
  if (!OPS_AGENTMAIL_SEND_KEY) throw new Error("Operations AgentMail credential is missing");
  const key = createHash("sha256").update(`${GITHUB_REPOSITORY}/${kind}/${incident || GITHUB_RUN_ID}`).digest("hex");
  const url = incident
    ? `https://github.com/${GITHUB_REPOSITORY}/issues/${incident}`
    : `https://github.com/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}`;
  await request("https://api.agentmail.to/v0/inboxes/sovereign-agents-ops%40agentmail.to/messages/send", {
    method: "POST",
    headers: { Authorization: `Bearer ${OPS_AGENTMAIL_SEND_KEY}`, "Content-Type": "application/json",
      "Idempotency-Key": `sa-${key}` },
    body: JSON.stringify({
      to: ["muse-agent1@agentmail.to"],
      subject: `Sovereign Agents operations: ${kind}`,
      text: `Inspect the production incident at ${url}. For a refresh failure, check the run log for the active deployment and rollback result.`,
    }),
  });
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [command, argument, incident] = process.argv.slice(2);
  try {
    if (command === "refresh") await refresh(argument);
    else if (command === "probe") await probe();
    else if (command === "heartbeat") await heartbeat();
    else if (command === "notify") await notify(argument, incident);
    else throw new Error("Unknown production operation");
  } catch (error) {
    console.error(error.message);
    if (error.cause instanceof Error) console.error(error.cause.message);
    process.exitCode = 1;
  }
}
