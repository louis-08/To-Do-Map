// Routes the Clerk proxy (proxy.ts) lets through without a Clerk session.
//
// The MCP endpoint and its OAuth discovery documents are called by AI clients
// that have no browser cookie. They authenticate themselves: /api/mcp checks
// the OAuth bearer token in the backend and answers 401 + WWW-Authenticate
// without one; the .well-known documents are public by definition (RFC 9728 /
// RFC 8414). Without this list, auth.protect() answers them with a 404.
export const PUBLIC_ROUTES = [
  "/sign-in(.*)",
  "/sign-up(.*)",
  "/apple-icon",
  "/manifest.webmanifest",
  "/api/mcp",
  "/api/mcp/(.*)",
  "/.well-known/oauth-protected-resource",
  "/.well-known/oauth-protected-resource/(.*)",
  "/.well-known/oauth-authorization-server",
  "/.well-known/oauth-authorization-server/(.*)",
];
