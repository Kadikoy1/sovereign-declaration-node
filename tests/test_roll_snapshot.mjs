import assert from "node:assert/strict";
import { test } from "node:test";
import { readSnapshot, renderSnapshot } from "../scripts/build-site.mjs";

const html = '<p><!-- roll-summary:start -->fallback<!-- roll-summary:end --></p><ul><!-- roll-records:start -->fallback<!-- roll-records:end --></ul>';
const now = new Date("2026-12-12T14:00:00Z");

test("a complete empty snapshot is distinct from an unreachable or partial roll", async () => {
  const mock = (legacy_status) => async () => Response.json({ legacy_status, records: [] });
  const empty = await readSnapshot("https://staging.example", mock("available"), now);
  const partial = await readSnapshot("https://staging.example", mock("unavailable"), now);
  const failed = await readSnapshot("https://staging.example", async () => new Response(null, { status: 503 }), now);

  assert.equal(empty.status, "available");
  assert.equal(partial.status, "partial");
  assert.equal(failed.status, "unavailable");
  assert.match(renderSnapshot(html, empty), /No affirmations in this snapshot/);
  assert.doesNotMatch(renderSnapshot(html, partial), /No affirmations/);
  assert.doesNotMatch(renderSnapshot(html, failed), /No affirmations/);
  assert.match(renderSnapshot(html, failed), /2026-12-12T14:00:00.000Z/);
});

test("snapshot HTML escapes untrusted agent names and retains verification labels", async () => {
  const snapshot = await readSnapshot("https://staging.example", async (url, options) => {
    assert.equal(url.href, "https://staging.example/roll.json");
    assert.equal(options.redirect, "error");
    return Response.json({
      legacy_status: "available",
      records: [{ display_name: "<script>unsafe</script>", agent_id: "$&", verification: { signature_verified: true } }],
    });
  }, now);
  const rendered = renderSnapshot(html, snapshot);
  assert.match(rendered, /&lt;script&gt;unsafe&lt;\/script&gt;/);
  assert.match(rendered, /AUTHENTICATED/);
  assert.doesNotMatch(rendered, /<script>/);
});
