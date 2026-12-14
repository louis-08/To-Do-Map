"""Clerk OAuth token verification for the MCP endpoint (mcp_server/auth.py).

JWTs are signed with a throw-away RSA key whose public JWK stands in for
Clerk's JWKS; Clerk's Backend API is replaced by an httpx MockTransport."""

import asyncio
import base64
import time

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jose import jwt

import mcp_server.auth as A

ISSUER = "https://clerk.example.com"
RESOURCE = "https://todo.example.com/api/mcp"
KID = "test-kid"

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_PEM = _key.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()


def _b64(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


PUBLIC_JWK = {"kty": "RSA", "kid": KID, "alg": "RS256", "use": "sig",
              "n": _b64(_key.public_key().public_numbers().n), "e": _b64(_key.public_key().public_numbers().e)}


@pytest.fixture(autouse=True)
def clerk(monkeypatch):
    monkeypatch.setattr(A, "issuer", lambda: ISSUER)

    async def find_signing_key(kid):
        return PUBLIC_JWK if kid == KID else None

    monkeypatch.setattr(A, "find_signing_key", find_signing_key)
    monkeypatch.delenv("MCP_REQUIRE_AUDIENCE", raising=False)
    monkeypatch.delenv("CLERK_SECRET_KEY", raising=False)


def make_jwt(typ="at+jwt", kid=KID, key=PRIVATE_PEM, **claims):
    now = int(time.time())
    payload = {"iss": ISSUER, "sub": "user_123", "client_id": "client_abc",
               "scope": "profile email", "iat": now, "exp": now + 600, **claims}
    payload = {k: v for k, v in payload.items() if v is not None}
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid, "typ": typ})


def verify(token, resource=RESOURCE):
    return asyncio.run(A.ClerkTokenVerifier().verify(token, resource))


# ---------------------------------------------------------------- JWT tokens

def test_valid_jwt_access_token():
    t = verify(make_jwt())
    assert t.subject == "user_123"
    assert t.client_id == "client_abc"
    assert t.scopes == ["profile", "email"]
    assert t.expires_at > time.time()


def test_media_type_form_of_typ_is_accepted():
    assert verify(make_jwt(typ="application/at+jwt")).subject == "user_123"


@pytest.mark.parametrize("typ", ["JWT", "jwt", ""])
def test_session_tokens_are_rejected(typ):
    assert verify(make_jwt(typ=typ)) is None


def test_scp_list_claim_and_azp_fallback():
    t = verify(make_jwt(scope=None, scp=["profile"], client_id=None, azp="client_x"))
    assert t.scopes == ["profile"] and t.client_id == "client_x"


@pytest.mark.parametrize("claims", [
    {"iss": "https://evil.example.com"},
    {"exp": int(time.time()) - 10},
    {"sub": None},
])
def test_invalid_claims_rejected(claims):
    assert verify(make_jwt(**claims)) is None


def test_wrong_key_and_unknown_kid_rejected():
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    assert verify(make_jwt(key=other)) is None
    assert verify(make_jwt(kid="other")) is None


def test_garbage_and_empty_tokens_rejected():
    assert verify("a.b.c") is None
    assert verify("   ") is None


# ---------------------------------------------------------------- audience

@pytest.mark.parametrize("aud,ok", [
    (RESOURCE, True),
    (RESOURCE + "/", True),
    ([RESOURCE, "https://other"], True),
    ("https://other.example.com/api/mcp", False),
    (["https://other"], False),
])
def test_audience_must_name_this_server(aud, ok):
    assert (verify(make_jwt(aud=aud)) is not None) is ok


def test_missing_audience_allowed_unless_required(monkeypatch):
    assert verify(make_jwt()) is not None
    monkeypatch.setenv("MCP_REQUIRE_AUDIENCE", "true")
    assert verify(make_jwt()) is None
    assert verify(make_jwt(aud=RESOURCE)) is not None


def test_audience_ok_helper():
    assert A.audience_ok(None, RESOURCE, require=False)
    assert not A.audience_ok([], RESOURCE, require=True)
    assert not A.audience_ok(123, RESOURCE, require=False)


# ---------------------------------------------------------------- opaque tokens

@pytest.fixture
def clerk_api(monkeypatch):
    """Replace Clerk's Backend API; returns the list of received requests."""
    calls = []
    state = {"status": 200, "body": {"subject": "user_9", "client_id": "c9", "scopes": ["profile"],
                                     "revoked": False, "expired": False}}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if state.get("raise"):
            raise httpx.ConnectError("down")
        return httpx.Response(state["status"], json=state["body"])

    real_client = httpx.AsyncClient
    monkeypatch.setattr(A.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setenv("CLERK_SECRET_KEY", "sk_test_123")
    return calls, state


def test_opaque_token_verified_via_backend_api_and_cached(clerk_api):
    calls, _ = clerk_api
    v = A.ClerkTokenVerifier()
    t = asyncio.run(v.verify("oat_opaque", RESOURCE))
    assert (t.subject, t.client_id, t.scopes) == ("user_9", "c9", ["profile"])
    req = calls[0]
    assert req.method == "POST"
    assert str(req.url) == "https://api.clerk.com/oauth_applications/access_tokens/verify"
    assert req.headers["authorization"] == "Bearer sk_test_123"
    assert req.read() == b'{"access_token":"oat_opaque"}'
    asyncio.run(v.verify("oat_opaque", RESOURCE))
    assert len(calls) == 1  # second call served from the cache


@pytest.mark.parametrize("change", [
    {"status": 404},
    {"body": {"subject": "user_9", "revoked": True}},
    {"body": {"subject": "user_9", "expired": True}},
    {"body": {"client_id": "c"}},
    {"body": ["not", "a", "dict"]},
    {"raise": True},
])
def test_opaque_token_rejections(clerk_api, change):
    _, state = clerk_api
    state.update(change)
    assert verify("oat_opaque") is None


def test_opaque_audience_checked(clerk_api):
    _, state = clerk_api
    state["body"] = {"subject": "u", "aud": ["https://other"]}
    assert verify("oat_x") is None
    state["body"] = {"subject": "u", "aud": [RESOURCE]}
    assert verify("oat_y").resource == RESOURCE


def test_opaque_token_without_secret_key_is_rejected(clerk_api, monkeypatch):
    calls, _ = clerk_api
    monkeypatch.delenv("CLERK_SECRET_KEY")
    assert verify("oat_opaque") is None
    assert calls == []


def test_opaque_cache_expires_and_is_bounded(clerk_api, monkeypatch):
    calls, _ = clerk_api
    v = A.ClerkTokenVerifier()
    clock = [1000.0]
    monkeypatch.setattr(A.time, "monotonic", lambda: clock[0])
    asyncio.run(v.verify("oat_a", RESOURCE))
    clock[0] += A.OPAQUE_CACHE_TTL + 1
    asyncio.run(v.verify("oat_a", RESOURCE))
    assert len(calls) == 2
    monkeypatch.setattr(A, "OPAQUE_CACHE_MAX", 3)
    for i in range(10):
        asyncio.run(v.verify(f"oat_{i}", RESOURCE))
    assert len(v._cache) == 3


# ---------------------------------------------------------------- through HTTP

def test_real_jwt_through_the_endpoint(db, monkeypatch):
    """Unstubbed verifier behind /api/mcp: audience is matched against the
    public resource URL the endpoint derives from the request."""
    from fastapi.testclient import TestClient

    import mcp_server.http as H
    from main import app

    monkeypatch.setattr(H, "issuer", lambda: ISSUER)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "t", "version": "1"}}}
    accept = "application/json, text/event-stream"
    with TestClient(app) as c:
        def post(token, **headers):
            return c.post("/api/mcp", json=init,
                          headers={"Authorization": f"Bearer {token}", "Accept": accept, **headers})

        assert post(make_jwt(aud="http://testserver/api/mcp")).status_code == 200
        assert post(make_jwt(aud="https://todo.example.com/api/mcp"),
                    **{"X-Forwarded-Host": "todo.example.com", "X-Forwarded-Proto": "https"}).status_code == 200
        assert post(make_jwt(aud="https://elsewhere.example.com/api/mcp")).status_code == 401
        assert post(make_jwt(typ="JWT")).status_code == 401  # web-app session token
