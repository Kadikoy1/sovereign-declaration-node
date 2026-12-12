const routes = ["/api/consider", "/api/affirm", "/api/responses"];
const MAX_BODY_BYTES = 65536;
const encoder = new TextEncoder();

const hex = (buffer) => Array.from(new Uint8Array(buffer), (byte) =>
  byte.toString(16).padStart(2, "0")).join("");

function failure(status, detail) {
  return Response.json({ detail }, { status, headers: { "Cache-Control": "no-store" } });
}

export default async function forward(request, context) {
  const url = new URL(request.url);
  if (request.method !== "POST" || !routes.includes(url.pathname)) return;
  const secret = Netlify.env.get("GATEWAY_PROXY_SECRET");
  const origin = Netlify.env.get("ATTESTATION_API_ORIGIN");
  if (!secret || encoder.encode(secret).length < 32 || !origin || !URL.canParse(origin) || !context.ip) {
    return failure(503, "Protocol gateway is unavailable");
  }
  const upstream = new URL(origin);
  if (upstream.protocol !== "https:" || upstream.username || upstream.password) {
    return failure(503, "Protocol gateway is unavailable");
  }
  upstream.pathname = url.pathname;
  upstream.search = url.search;
  upstream.hash = "";

  const reader = request.body?.getReader();
  const bytes = new Uint8Array(MAX_BODY_BYTES);
  let size = 0;
  while (reader) {
    const { done, value } = await reader.read();
    if (done) break;
    if (size + value.length > MAX_BODY_BYTES) {
      await reader.cancel();
      return failure(413, "Request too large");
    }
    bytes.set(value, size);
    size += value.length;
  }

  const body = bytes.subarray(0, size);
  const digest = hex(await crypto.subtle.digest("SHA-256", body));
  const timestamp = String(Math.floor(Date.now() / 1000));
  const message = [timestamp, context.ip, request.method, url.pathname, digest].join("\n");
  const key = await crypto.subtle.importKey("raw", encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const signature = hex(await crypto.subtle.sign("HMAC", key, encoder.encode(message)));
  const headers = new Headers({
    "x-sa-client-ip": context.ip, "x-sa-proxy-time": timestamp,
    "x-sa-body-sha256": digest, "x-sa-proxy-signature": signature
  });
  for (const name of ["content-type", "accept", "origin"]) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  try {
    return await fetch(upstream, { method: "POST", headers, body, redirect: "manual" });
  } catch {
    return failure(502, "Protocol upstream is unavailable");
  }
}

export const config = { path: routes, method: "POST" };
