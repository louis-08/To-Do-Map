"""Serverless-safe HTTP surface of the MCP server.

Routes (registered on the FastAPI app by `register`):

    POST/GET/DELETE /api/mcp                         MCP Streamable HTTP endpoint
    GET /.well-known/oauth-protected-resource[/api/mcp]   RFC 9728 metadata
    GET /.well-known/oauth-authorization-server[/api/mcp] Clerk's RFC 8414
                                                     metadata, relayed for older
                                                     clients that look on this origin

Why not `mcp.streamable_http_app()` with a lifespan? On Vercel every request
may hit a cold, short-lived instance, and the SDK's session manager needs a
running task group from the ASGI lifespan. Instead each request gets its own
stateless session manager (no MCP session id, JSON responses, no SSE). That
is exactly what the SDK's stateless mode does internally per request, minus
the dependency on a long-lived process, so no state is lost between
instances.

Auth: every MCP request needs `Authorization: Bearer <Clerk OAuth token>`.
Without a valid token the endpoint answers 401 with a WWW-Authenticate header
pointing to the protected-resource metadata, which starts the client's OAuth
flow against Clerk.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

import httpx
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.authentication import AuthCredentials
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from auth import issuer
from mcp_server.auth import ClerkTokenVerifier
from mcp_server.tools import mcp

log = logging.getLogger("mcp.http")

MCP_PATH = "/api/mcp"
PRM_PATH = "/.well-known/oauth-protected-resource"
ASM_PATH = "/.well-known/oauth-authorization-server"
AS_METADATA_TTL = 3600.0

# Clerk refuses "openid" for dynamically registered clients; advertising an
# empty list makes clients fall back to Clerk's own list (which has openid)
# and fail with invalid_scope. Overridable via MCP_SCOPES (space separated).
DEFAULT_SCOPES = ["profile", "email"]

verifier = ClerkTokenVerifier()
_as_metadata_cache: dict[str, tuple[float, dict]] = {}


def scopes_supported() -> list[str]:
    raw = os.environ.get("MCP_SCOPES")
    return raw.split() if raw and raw.strip() else list(DEFAULT_SCOPES)


def public_base_url(conn: HTTPConnection) -> str:
    """Public origin of this deployment, e.g. https://todo-map.vercel.app.

    MCP_PUBLIC_URL wins. Otherwise the forwarded headers set by Vercel (or a
    local proxy) are used, then the Host header.
    """
    configured = os.environ.get("MCP_PUBLIC_URL", "").strip()
    if configured:
        return configured.rstrip("/")
    headers = conn.headers
    proto = (headers.get("x-forwarded-proto") or conn.url.scheme).split(",")[0].strip()
    host = (headers.get("x-forwarded-host") or headers.get("host") or conn.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


def resource_url(conn: HTTPConnection) -> str:
    return public_base_url(conn) + MCP_PATH


def resource_metadata_url(conn: HTTPConnection) -> str:
    return public_base_url(conn) + PRM_PATH + MCP_PATH


def protected_resource_metadata(conn: HTTPConnection) -> dict[str, Any]:
    return {
        "resource": resource_url(conn),
        "authorization_servers": [issuer()],
        "scopes_supported": scopes_supported(),
        "bearer_methods_supported": ["header"],
        "resource_name": "To-Do Map",
    }


def _cors(resp: JSONResponse) -> JSONResponse:
    # Discovery documents are public; browser-based MCP clients read them cross-origin.
    resp.headers["Access-Control-Allow-Origin"] = "*"
    return resp


async def protected_resource_endpoint(request: Request) -> JSONResponse:
    return _cors(JSONResponse(protected_resource_metadata(request)))


async def authorization_server_endpoint(request: Request) -> JSONResponse:
    url = issuer() + ASM_PATH
    cached = _as_metadata_cache.get(url)
    if cached and cached[0] > time.monotonic():
        return _cors(JSONResponse(cached[1]))
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("Could not load Clerk authorization server metadata: %s", exc)
        return _cors(JSONResponse({"error": "authorization server metadata unavailable"}, status_code=502))
    _as_metadata_cache[url] = (time.monotonic() + AS_METADATA_TTL, data)
    return _cors(JSONResponse(data))


def _bearer(conn: HTTPConnection) -> str | None:
    value = conn.headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


async def _unauthorized(scope: Scope, receive: Receive, send: Send, conn: HTTPConnection, error: str | None) -> None:
    parts = []
    if error:
        parts += [f'error="{error}"', 'error_description="The access token is invalid or expired"']
    parts += [f'resource_metadata="{resource_metadata_url(conn)}"', f'scope="{" ".join(scopes_supported())}"']
    resp = JSONResponse(
        {"error": error or "unauthorized", "error_description": "Sign in with your To-Do Map account"},
        status_code=401,
        headers={"WWW-Authenticate": "Bearer " + ", ".join(parts)},
    )
    await resp(scope, receive, send)


class MCPEndpoint:
    """ASGI app: authenticate, then serve one stateless MCP request."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        conn = HTTPConnection(scope)
        if scope["method"] != "POST":
            # GET would open a server-to-client SSE stream that never ends and
            # pin the serverless function until its timeout; DELETE ends a
            # session, and there are none. The spec allows 405 for both.
            resp = JSONResponse(
                {"jsonrpc": "2.0", "id": None,
                 "error": {"code": -32000, "message": "Method not allowed: this stateless server only accepts POST"}},
                status_code=405, headers={"Allow": "POST"},
            )
            await resp(scope, receive, send)
            return
        token = _bearer(conn)
        access = await verifier.verify(token, resource_url(conn)) if token else None
        if access is None:
            await _unauthorized(scope, receive, send, conn, "invalid_token" if token else None)
            return

        user = AuthenticatedUser(access)
        scope["user"] = user
        scope["auth"] = AuthCredentials(access.scopes)
        ctx_token = auth_context_var.set(user)  # read by tools.current_user()
        try:
            manager = StreamableHTTPSessionManager(
                # The low-level server behind MCPServer: the session manager
                # wants a lowlevel Server. mcp is pinned, see requirements.txt.
                app=mcp._lowlevel_server,
                json_response=True,
                stateless=True,
                # DNS-rebinding protection guards local servers; this one is
                # public and every request needs a bearer token anyway.
                security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
            )
            async with manager.run():
                await manager.handle_request(scope, receive, send)
        finally:
            auth_context_var.reset(ctx_token)


def register(app) -> None:
    """Add the MCP endpoint and the discovery documents to the FastAPI app."""
    endpoint = MCPEndpoint()
    for path in (MCP_PATH, MCP_PATH + "/"):
        # A class instance is mounted as a raw ASGI app (no slash redirect).
        app.router.add_route(path, endpoint, methods=["GET", "POST", "DELETE"], include_in_schema=False)
    for path in (PRM_PATH, PRM_PATH + MCP_PATH):
        app.router.add_route(path, protected_resource_endpoint, methods=["GET"], include_in_schema=False)
    for path in (ASM_PATH, ASM_PATH + MCP_PATH):
        app.router.add_route(path, authorization_server_endpoint, methods=["GET"], include_in_schema=False)
