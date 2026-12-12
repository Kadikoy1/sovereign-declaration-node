import assert from "node:assert/strict";
import { createHash, createHmac } from "node:crypto";
import { test } from "node:test";

import forward, { config } from "../netlify/edge-functions/protocol.js";

const SECRET = "test-secret".repeat(4);
const ENV = {
  GATEWAY_PROXY_SECRET: SECRET,
  ATTESTATION_API_ORIGIN: "https://isolated-node.example",
};
globalThis.Netlify = { env: { get: (name) => ENV[name] } };

test("the edge signs the trusted client IP and forwards raw POST results", async (t) => {
  t.mock.method(globalThis, "fetch", async (url, options) => {
    const body = '{"agent_id":"sample"}';
    assert.equal(String(url), "https://isolated-node.example/api/consider");
    assert.equal(options.method, "POST");
    assert.equal(options.redirect, "manual");
    assert.equal(new TextDecoder().decode(options.body), body);
    const ip = options.headers.get("x-sa-client-ip");
    assert.equal(ip, "192.0.2.4");
    assert.equal(options.headers.get("x-forwarded-for"), null);
    const digest = createHash("sha256").update(body).digest("hex");
    assert.equal(options.headers.get("x-sa-body-sha256"), digest);
    const timestamp = options.headers.get("x-sa-proxy-time");
    const expected = createHmac("sha256", SECRET)
      .update([timestamp, ip, "POST", "/api/consider", digest].join("\n")).digest("hex");
    assert.equal(options.headers.get("x-sa-proxy-signature"), expected);
    return Response.json({ detail: "Upstream error" }, {
      status: 422, headers: { "Cache-Control": "no-store" },
    });
  });
  const result = await forward(new Request("https://preview.example/api/consider", {
    method: "POST",
    headers: { "x-sa-client-ip": "192.0.2.99", "x-forwarded-for": "192.0.2.99" },
    body: '{"agent_id":"sample"}',
  }), { ip: "192.0.2.4" });
  assert.equal(result.status, 422);
  assert.equal(result.headers.get("cache-control"), "no-store");
  assert.deepEqual(await result.json(), { detail: "Upstream error" });
});

test("the edge excludes unrelated routes and rejects oversized POST bodies", async () => {
  assert.deepEqual(config.path, ["/api/consider", "/api/affirm", "/api/responses"]);
  assert.equal(await forward(new Request("https://preview.example/unrelated", { method: "POST" }), {}), undefined);
  const result = await forward(new Request("https://preview.example/api/affirm", {
    method: "POST", body: "x".repeat(65537),
  }), { ip: "192.0.2.4" });
  assert.equal(result.status, 413);
});
