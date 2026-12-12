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
    assert set(path for path in rewrites if path.startswith("/api/")) == {
        "/api/consider", "/api/affirm", "/api/responses",
    }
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
            assert path == "/" or path in rewrites or (SITE / path.lstrip("/")).is_file(), path
    assert "Disallow: /api/" in (SITE / "robots.txt").read_text()
    assert "/xmlrpc.php" not in rewrites


def test_gateway_post_origin_contract(client, rewrites):
    # Exercise the API upstream with the paths targeted by the Netlify rules.
    # A Netlify preview is needed separately to exercise the CDN itself.
    for path in ("/api/consider", "/api/affirm", "/api/responses"):
        response = client.post(rewrites[path], json={})
        assert response.status_code == 422
        assert response.headers["content-type"].startswith("application/json")
        assert response.headers["cache-control"] == "no-store"
    response = client.get(rewrites["/evidence/*"].replace(":splat", "missing"))
    assert response.status_code == 404
    assert response.json() == {"detail": "Evidence not found"}
