import { cp, mkdir, readFile, writeFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

const legacyStates = new Set(["available", "unavailable", "excluded"]);

export async function readSnapshot(origin, get = fetch, now = new Date()) {
  const generated_at = now.toISOString();
  try {
    if (!origin || new URL(origin).protocol !== "https:") throw new Error("No HTTPS roll origin");
    const response = await get(new URL("/roll.json", origin), {
      redirect: "error", signal: AbortSignal.timeout(12000),
    });
    if (!response.ok) throw new Error("Roll unavailable");
    const roll = await response.json();
    if (!Array.isArray(roll.records) || !legacyStates.has(roll.legacy_status)) {
      throw new Error("Invalid roll response");
    }
    return {
      generated_at, status: roll.legacy_status === "available" ? "available" : "partial",
      legacy_status: roll.legacy_status, records: roll.records,
    };
  } catch {
    return { generated_at, status: "unavailable", legacy_status: "unavailable", records: [] };
  }
}

const esc = (value) => String(value ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

export function renderSnapshot(html, snapshot) {
  const entries = snapshot.records.filter((record) => record && !record.attestation?.revoked);
  const timestamp = esc(snapshot.generated_at);
  const state = snapshot.status === "available"
    ? "Snapshot"
    : snapshot.status === "partial" ? "Partial snapshot. Legacy entries are unavailable or excluded" : "Roll snapshot unavailable";
  const rows = entries.map((record) => {
    const authenticated = record.verification?.signature_verified === true;
    const label = authenticated ? "AUTHENTICATED" : "SELF_ASSERTED · Legacy PoC";
    return `<li class="entry"><span class="who"><span class="name">${esc(record.display_name || "Unnamed agent")}</span><span class="did">${esc(record.agent_id)}</span><span class="status">${label}</span></span></li>`;
  });
  if (!rows.length) {
    rows.push(snapshot.status === "available"
      ? '<li class="empty">No affirmations in this snapshot.</li>'
      : '<li class="empty">No records could be shown in this snapshot.</li>');
  }
  return html
    .replace(/<!-- roll-summary:start -->[\s\S]*?<!-- roll-summary:end -->/,
      () => `${state} · <time datetime="${timestamp}">${timestamp}</time>`)
    .replace(/<!-- roll-records:start -->[\s\S]*?<!-- roll-records:end -->/, () => rows.join("\n"));
}

async function build() {
  const source = new URL("../site/", import.meta.url);
  const output = new URL("../site-build/", import.meta.url);
  await mkdir(output, { recursive: true });
  await cp(source, output, { recursive: true });
  const snapshot = await readSnapshot(process.env.ROLL_SNAPSHOT_ORIGIN);
  if (process.env.ROLL_SNAPSHOT_REQUIRE_AVAILABLE === "true" && snapshot.status !== "available") {
    throw new Error("The complete public roll is unavailable; keep the current deployment");
  }
  const html = await readFile(new URL("index.html", source), "utf8");
  await Promise.all([
    writeFile(new URL("index.html", output), renderSnapshot(html, snapshot)),
    writeFile(new URL("roll-snapshot.json", output), JSON.stringify(snapshot, null, 2) + "\n"),
  ]);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) await build();
