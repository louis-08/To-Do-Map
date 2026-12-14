"""The MCP HTTP surface (mcp_server/http.py): auth challenge, OAuth discovery
documents, and full protocol round trips with the official MCP client over
ASGI, in both the handshake era (2025-xx, initialize) and the stateless
2026-07-28 protocol."""

import asyncio
import json

import httpx
import httpx2
import pytest
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.provider import AccessToken

import mcp_server.http as H

ISSUER = "https://clerk.example.com"
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
ACCEPT = {"Accept": "application/json, text/event-stream"}


@pytest.fixture(autouse=True)
def env(monkeypatch, db):
    monkeypatch.setattr(H, "issuer", lambda: ISSUER)
    monkeypatch.delenv("MCP_PUBLIC_URL", raising=False)
    monkeypatch.delenv("MCP_SCOPES", raising=False)
    seen = []

    async def verify(token, resource):
        seen.append(resource)
        if token.startswith("good-"):
            return AccessToken(token=token, client_id="c", subject=token[5:], scopes=["profile"])
        return None

    monkeypatch.setattr(H.verifier, "verify", verify)
    H._as_metadata_cache.clear()
    return seen


@pytest.fixture
def app():
    from main import app
    return app


@pytest.fixture
def http(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        yield c


def bearer(user="user_a"):
    return {"Authorization": f"Bearer good-{user}", **ACCEPT}


# ---------------------------------------------------------------- auth challenge

def test_missing_token_gets_oauth_challenge(http):
    r = http.post("/api/mcp", json=INIT, headers=ACCEPT)
    assert r.status_code == 401
    www = r.headers["www-authenticate"]
    assert www.startswith("Bearer ")
    assert 'resource_metadata="http://testserver/.well-known/oauth-protected-resource/api/mcp"' in www
    assert 'scope="profile email"' in www
    assert "error=" not in www  # no token is not an invalid token (RFC 6750 3.1)


def test_invalid_token_gets_invalid_token_error(http):
    r = http.post("/api/mcp", json=INIT, headers={"Authorization": "Bearer nope", **ACCEPT})
    assert r.status_code == 401
    assert 'error="invalid_token"' in r.headers["www-authenticate"]
    r = http.post("/api/mcp", json=INIT, headers={"Authorization": "Basic Zm9vOmJhcg==", **ACCEPT})
    assert r.status_code == 401


def test_token_is_checked_against_the_public_resource_url(http, env):
    http.post("/api/mcp", json=INIT, headers={**bearer(), "X-Forwarded-Host": "todo.example.com",
                                              "X-Forwarded-Proto": "https"})
    assert env[-1] == "https://todo.example.com/api/mcp"


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_get_and_delete_answer_405_instead_of_hanging(http, method):
    # A GET would otherwise open an endless SSE stream (serverless timeout).
    r = http.request(method, "/api/mcp", headers=bearer())
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"


def test_other_methods_are_rejected_by_the_route(http):
    assert http.put("/api/mcp", headers=bearer()).status_code == 405


def test_malformed_json_is_a_jsonrpc_parse_error(http):
    r = http.post("/api/mcp", content=b"{bad json", headers={**bearer(), "Content-Type": "application/json"})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == -32700


def test_trailing_slash_path_is_served_without_redirect(http):
    r = http.post("/api/mcp/", json=INIT, headers=bearer(), follow_redirects=False)
    assert r.status_code == 200


def test_initialize_with_valid_token(http):
    r = http.post("/api/mcp", json=INIT, headers=bearer())
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    result = r.json()["result"]
    assert result["serverInfo"]["name"] == "TodoMap"
    assert "tools" in result["capabilities"]
    assert "get_overview" in result["instructions"]
    assert "mcp-session-id" not in r.headers  # stateless: nothing to keep between instances


# ---------------------------------------------------------------- discovery documents

@pytest.mark.parametrize("path", ["/.well-known/oauth-protected-resource",
                                  "/.well-known/oauth-protected-resource/api/mcp"])
def test_protected_resource_metadata(http, path):
    r = http.get(path, headers={"X-Forwarded-Host": "todo.example.com", "X-Forwarded-Proto": "https"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == "*"
    assert r.json() == {
        "resource": "https://todo.example.com/api/mcp",
        "authorization_servers": [ISSUER],
        "scopes_supported": ["profile", "email"],
        "bearer_methods_supported": ["header"],
        "resource_name": "To-Do Map",
    }


def test_public_url_and_scopes_overrides(http, monkeypatch):
    monkeypatch.setenv("MCP_PUBLIC_URL", "https://todo.example.org/")
    monkeypatch.setenv("MCP_SCOPES", "profile")
    body = http.get("/.well-known/oauth-protected-resource", headers={"X-Forwarded-Host": "evil"}).json()
    assert body["resource"] == "https://todo.example.org/api/mcp"
    assert body["scopes_supported"] == ["profile"]


@pytest.fixture
def clerk_metadata(monkeypatch):
    calls = []
    state = {"status": 200}

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(state["status"], json={"issuer": ISSUER, "token_endpoint": ISSUER + "/oauth/token"})

    real = httpx.AsyncClient
    monkeypatch.setattr(H.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return calls, state


@pytest.mark.parametrize("path", ["/.well-known/oauth-authorization-server",
                                  "/.well-known/oauth-authorization-server/api/mcp"])
def test_authorization_server_metadata_is_relayed_and_cached(http, clerk_metadata, path):
    calls, _ = clerk_metadata
    for _ in range(2):
        r = http.get(path)
        assert r.status_code == 200
        assert r.json()["token_endpoint"] == ISSUER + "/oauth/token"
    assert calls == [ISSUER + "/.well-known/oauth-authorization-server"]


def test_authorization_server_metadata_upstream_failure(http, clerk_metadata):
    _, state = clerk_metadata
    state["status"] = 500
    assert http.get("/.well-known/oauth-authorization-server").status_code == 502


def test_mcp_routes_are_not_in_the_openapi_schema(http):
    paths = http.get("/api/openapi.json").json()["paths"]
    assert not any("mcp" in p or "well-known" in p for p in paths)


# ---------------------------------------------------------------- full client round trips

def run_client(app, mode, user, script):
    async def go():
        transport = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://testserver",
                                      headers={"Authorization": f"Bearer good-{user}"}) as hc:
            async with Client(streamable_http_client("http://testserver/api/mcp", http_client=hc),
                              mode=mode) as client:
                return await script(client)
    return asyncio.run(go())


def payload(result):
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


@pytest.mark.parametrize("mode", ["legacy", "auto", "2026-07-28"])
def test_official_client_round_trip(app, db, mode):
    async def script(client):
        tools = await client.list_tools()
        created = payload(await client.call_tool(
            "create_task", {"text": "Via MCP", "date": "2026-12-17", "priority": "high"}))
        listed = payload(await client.call_tool("list_tasks", {"start": "2026-12-01", "end": "2026-12-31"}))
        bad = await client.call_tool("update_task", {"task_id": "missing", "text": "x"})
        invalid = await client.call_tool("create_task", {"text": "x", "date": "not-a-date"})
        return tools, created, listed, bad, invalid

    tools, created, listed, bad, invalid = run_client(app, mode, "user_a", script)
    assert {t.name for t in tools.tools} >= {"create_task", "get_overview", "delete_task"}
    assert created["task"]["priority"] == "high"
    assert [t["text"] for t in listed["tasks"]] == ["Via MCP"]
    assert bad.is_error and "No task with id" in bad.content[0].text
    assert invalid.is_error
    assert [(t["user_id"], t["text"]) for t in db.tables["tasks"]] == [("user_a", "Via MCP")]


def test_users_are_isolated_over_the_protocol(app, db):
    async def create(client):
        return payload(await client.call_tool("create_task", {"text": "privat", "date": "2026-12-17"}))

    async def snoop(client):
        listed = payload(await client.call_tool("list_tasks", {"start": "2026-12-01", "end": "2026-12-31"}))
        return listed, await client.call_tool("delete_task", {"task_id": task_id})

    task_id = run_client(app, "legacy", "user_a", create)["task"]["id"]
    listed, deleted = run_client(app, "legacy", "user_b", snoop)
    assert listed["tasks"] == []
    assert deleted.is_error
    assert [t["id"] for t in db.tables["tasks"]] == [task_id]
