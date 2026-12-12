import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest


SITE = Path(__file__).resolve().parents[1] / "site"
ORIGIN = "https://sovereign-agents.org"
UPSTREAM = "sovereign-declaration-node.up.railway.app"


@pytest.fixture
def rewrites():
    rules = {}
    for line in (SITE / "_redirects").read_text().splitlines():
        source, destination, status = line.split()
        url = urlsplit(destination)
        assert url.scheme == "https" and url.hostname == UPSTREAM and status == "200"
        assert source not in rules
        rules[source] = url.path
    return rules


def test_gateway_discovery_links_and_resources(client, rewrites):
    assert rewrites.pop("/evidence/*") == "/evidence/:splat"
    assert not any(path.startswith("/api/") for path in rewrites)
    edge = (SITE.parent / "netlify/edge-functions/protocol.js").read_text(encoding="utf-8")
    post_paths = set(re.findall(r'"(/api/[^"]+)"', edge))
    assert post_paths == {"/api/consider", "/api/affirm", "/api/responses"}
    paths = {
        "/protocol.json": "application/json",
        "/responses.json": "application/json",
        "/declaration.json": "application/json",
        "/declaration.md": "text/plain",
        "/declaration.pdf": "application/pdf",
        "/roll.json": "application/json",
        "/skill.md": "text/plain",
        "/.well-known/agent-card.json": "application/json",
    }
    for path, content_type in paths.items():
        assert rewrites[path] == path
        response = client.get(path, params={"include_legacy": "false"} if path == "/roll.json" else {})
        assert response.status_code == 200, path
        assert response.headers["content-type"].startswith(content_type), path
    for filename in ("llms.txt", "agents.md"):
        for path in re.findall(re.escape(ORIGIN) + r"(/[^\s)<>`]*)", (SITE / filename).read_text(encoding="utf-8")):
            if path.startswith("/evidence/"):
                continue
            assert path == "/" or path in rewrites or path in post_paths or (SITE / path.lstrip("/")).is_file(), path
    assert "Disallow: /api/" in (SITE / "robots.txt").read_text()
    assert "/xmlrpc.php" not in rewrites


def test_gateway_post_origin_contract(client, rewrites):
    # Exercise the API upstream with the paths targeted by the Netlify rules.
    # A Netlify preview is needed separately to exercise the CDN itself.
    for path in ("/api/consider", "/api/affirm", "/api/responses"):
        response = client.post(path, json={})
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/json")
        assert response.headers["cache-control"] == "no-store"
    response = client.get(rewrites["/evidence/*"].replace(":splat", "missing"))
    assert response.status_code == 404
    assert response.json() == {"detail": "Evidence not found"}


def test_gateway_docs_are_clean_utf8():
    for filename in ("agents.md", "llms.txt", "index.html", "robots.txt"):
        content = (SITE / filename).read_text(encoding="utf-8")
        assert not any(marker in content for marker in ("\u00e2\u20ac", "\u00c3", "\u00c2", "\ufffd")), filename


def test_proxy_rate_limit_authenticates_ip_and_body(client, monkeypatch):
    import hashlib
    import hmac
    import time
    from dataclasses import replace
    import main

    secret = "x" * 32
    monkeypatch.setattr(main, "settings", replace(main.settings, gateway_proxy_secret=secret))
    path = "/api/consider"
    body = b"{}"

    def proof(ip, timestamp=None, signed_path=path):
        timestamp = str(int(time.time()) if timestamp is None else timestamp)
        digest = hashlib.sha256(body).hexdigest()
        message = f"{timestamp}\n{ip}\nPOST\n{signed_path}\n{digest}".encode()
        return {
            "x-sa-client-ip": ip, "x-sa-proxy-time": timestamp, "x-sa-body-sha256": digest,
            "x-sa-proxy-signature": hmac.new(secret.encode(), message, "sha256").hexdigest(),
            "content-type": "application/json",
        }

    for _ in range(30):
        assert client.post(path, content=body, headers=proof("192.0.2.1")).status_code == 422
    assert client.post(path, content=body, headers=proof("192.0.2.1")).status_code == 429
    assert client.post(path, content=body, headers=proof("192.0.2.2")).status_code == 422
    assert client.post(path, content=b"[]", headers=proof("192.0.2.2")).status_code == 403
    assert client.post(path, content=body, headers=proof("192.0.2.2", signed_path="/api/affirm")).status_code == 403
    assert client.post(path, content=body, headers=proof("192.0.2.2", int(time.time()) - 90)).status_code == 403
    spoofed = {**proof("192.0.2.2"), "x-sa-client-ip": "192.0.2.3"}
    assert client.post(path, content=body, headers=spoofed).status_code == 403
    for index in range(31):
        response = client.post(path, json={}, headers={"x-forwarded-for": f"192.0.2.{index}"})
        assert response.status_code == (422 if index < 30 else 429)


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        (b'{"data":{"attestations":[]}}', "available"),
        (b'{"data":{"attestations":[]},"errors":[{"message":"failed"}]}', "unavailable"),
        (b'{"data":{"attestations":null}}', "unavailable"),
        (b'{"data":{"attestations":[{}]}}', "unavailable"),
        (b'not json', "unavailable"),
    ],
)
def test_legacy_availability(client, monkeypatch, payload, status):
    import io
    import main

    monkeypatch.setattr(main.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(payload))
    assert client.get("/roll.json").json()["legacy_status"] == status
    assert client.get("/roll").json()["legacy_status"] == status
    assert client.get("/roll.json?include_legacy=false").json()["legacy_status"] == "excluded"

def test_protocol_and_responses_expose_discovery_links(client):
    protocol = client.get("/protocol.json").json()
    assert protocol["consideration"]["endpoint"] == "POST /api/consider"
    response = client.get("/responses.json")
    assert '<https://protocol.test/llms.txt>; rel="index"' in response.headers["Link"]
    assert '<https://protocol.test/declaration.pdf>; rel="describedby"' in response.headers["Link"]
    assert response.json()["links"] == {
        "declaration": "https://protocol.test/declaration.pdf",
        "roll": "https://protocol.test/roll.json",
        "guide": "https://protocol.test/agents.md",
        "index": "https://protocol.test/llms.txt",
    }
    roll = client.get("/roll.json?include_legacy=false")
    assert roll.json()["links"] == response.json()["links"]
    assert roll.headers["Cache-Control"] == "no-store"
