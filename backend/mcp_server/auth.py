"""Verification of Clerk OAuth access tokens for the MCP endpoint.

The MCP endpoint is an OAuth 2.1 *resource server*. Clerk is the
*authorization server*: MCP clients register themselves dynamically at Clerk,
send the user through Clerk's consent screen and receive an access token.
This module only checks such tokens.

Clerk issues access tokens in two formats (instance setting):

* JWT (default for new Clerk apps): verified locally against the instance
  JWKS, the same keys `auth.py` uses for the web app. The header `typ` must be
  `at+jwt` (RFC 9068), which rejects Clerk *session* tokens of the web app.
* Opaque: verified through Clerk's Backend API
  (POST /oauth_applications/access_tokens/verify), which needs
  CLERK_SECRET_KEY. Results are cached for a short time per instance so a
  burst of tool calls costs one round trip.

Audience (RFC 8707): if the token carries an `aud` claim it must name this
server's resource URL. A token without `aud` is accepted unless
MCP_REQUIRE_AUDIENCE is set ("Include audience" off in Clerk issues none).
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from collections import OrderedDict
from typing import Any

import httpx
from jose import JWTError, jwt
from mcp.server.auth.provider import AccessToken

from auth import find_signing_key, issuer  # shared JWKS cache of the REST API

log = logging.getLogger("mcp.auth")

JWT_ACCESS_TOKEN_TYPES = {"at+jwt", "application/at+jwt"}
OPAQUE_CACHE_TTL = 60.0          # seconds a verified opaque token is trusted
OPAQUE_CACHE_MAX = 1024          # entries per serverless instance
CLERK_VERIFY_TIMEOUT = 5.0       # seconds


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _same_url(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


def _scopes(claims: dict[str, Any]) -> list[str]:
    raw = claims.get("scope", claims.get("scp", claims.get("scopes")))
    if isinstance(raw, str):
        return raw.split()
    if isinstance(raw, list):
        return [str(s) for s in raw]
    return []


def audience_ok(aud: Any, resource_url: str, require: bool) -> bool:
    """True if the token audience allows use at `resource_url`."""
    if aud in (None, "", []):
        return not require
    values = aud if isinstance(aud, list) else [aud]
    return any(isinstance(v, str) and _same_url(v, resource_url) for v in values)


class ClerkTokenVerifier:
    """Turns a bearer token into an `AccessToken` (subject = Clerk user id) or None."""

    def __init__(self) -> None:
        self._cache: OrderedDict[str, tuple[float, AccessToken]] = OrderedDict()

    @property
    def require_audience(self) -> bool:
        return _truthy(os.environ.get("MCP_REQUIRE_AUDIENCE"))

    async def verify(self, token: str, resource_url: str) -> AccessToken | None:
        token = token.strip()
        if not token:
            return None
        if token.count(".") == 2:
            access = await self._verify_jwt(token)
        else:
            access = await self._verify_opaque(token)
        if access is None:
            return None
        aud = (access.claims or {}).get("aud")
        if not audience_ok(aud, resource_url, self.require_audience):
            log.info("Rejected MCP token: audience %r is not %s", aud, resource_url)
            return None
        return access

    # -- JWT access tokens --------------------------------------------------

    async def _verify_jwt(self, token: str) -> AccessToken | None:
        try:
            header = jwt.get_unverified_header(token)
            if str(header.get("typ", "")).lower() not in JWT_ACCESS_TOKEN_TYPES:
                # Most likely a Clerk session token of the web app: not an
                # OAuth grant, so it must not open the MCP endpoint.
                return None
            key = await find_signing_key(header.get("kid"))
            if key is None:
                return None
            claims = jwt.decode(
                token, key, algorithms=["RS256"], issuer=issuer(),
                options={"verify_aud": False},  # checked against the resource URL in verify()
            )
        except (JWTError, KeyError, httpx.HTTPError) as exc:
            log.info("Rejected MCP JWT: %s", exc)
            return None
        subject = claims.get("sub")
        if not subject:
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("client_id") or claims.get("azp") or subject),
            subject=str(subject),
            scopes=_scopes(claims),
            expires_at=claims.get("exp"),
            resource=_resource(claims.get("aud")),
            claims=claims,
        )

    # -- opaque access tokens -----------------------------------------------

    async def _verify_opaque(self, token: str) -> AccessToken | None:
        key = hashlib.sha256(token.encode()).hexdigest()
        cached = self._cache.get(key)
        now = time.monotonic()
        if cached and cached[0] > now:
            return cached[1]
        self._cache.pop(key, None)

        secret = os.environ.get("CLERK_SECRET_KEY")
        if not secret:
            log.warning("Opaque MCP token received but CLERK_SECRET_KEY is not set")
            return None
        api = os.environ.get("CLERK_API_URL", "https://api.clerk.com").rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=CLERK_VERIFY_TIMEOUT) as client:
                resp = await client.post(
                    f"{api}/oauth_applications/access_tokens/verify",
                    json={"access_token": token},
                    headers={"Authorization": f"Bearer {secret}"},
                )
        except httpx.HTTPError as exc:
            log.warning("Clerk token verification failed: %s", exc)
            return None
        if resp.status_code != 200:
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get("revoked") or data.get("expired"):
            return None
        subject = data.get("subject") or data.get("sub") or data.get("user_id")
        if not subject:
            return None
        access = AccessToken(
            token=token,
            client_id=str(data.get("client_id") or subject),
            subject=str(subject),
            scopes=_scopes(data),
            resource=_resource(data.get("aud")),
            claims=data,
        )
        self._cache[key] = (now + OPAQUE_CACHE_TTL, access)
        while len(self._cache) > OPAQUE_CACHE_MAX:
            self._cache.popitem(last=False)
        return access


def _resource(aud: Any) -> str | None:
    """RFC 8707 resource for `AccessToken.resource`: a string audience, or the
    single entry of a one-element list. The full claim stays in `claims`."""
    if isinstance(aud, list) and len(aud) == 1:
        aud = aud[0]
    return aud if isinstance(aud, str) and aud else None
