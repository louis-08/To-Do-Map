// Helpers for the "AI integration (MCP)" settings card.
//
// The MCP endpoint lives on the backend at <origin>/api/mcp. Its OAuth
// protected-resource metadata (RFC 9728) is public, so fetching it doubles as
// a health check and tells us the exact URL the server expects clients to use.

export const MCP_PATH = "/api/mcp";
export const PRM_PATH = "/.well-known/oauth-protected-resource" + MCP_PATH;

/** Origin that serves the backend: the origin of NEXT_PUBLIC_API_URL when it
 *  is an absolute URL (local dev), else the page's own origin (Vercel). */
export function backendOrigin(apiUrl: string | undefined, pageOrigin: string): string {
  if (apiUrl) {
    try {
      return new URL(apiUrl).origin;
    } catch {
      // relative value such as "/api": same origin
    }
  }
  return pageOrigin.replace(/\/+$/, "");
}

export function defaultMcpUrl(origin: string): string {
  return origin + MCP_PATH;
}

export function metadataUrl(origin: string): string {
  return origin + PRM_PATH;
}

/** The `resource` URL from protected-resource metadata, or null if the body
 *  is not valid metadata (e.g. the frontend's HTML answered instead). */
export function resourceFromMetadata(body: unknown): string | null {
  if (!body || typeof body !== "object") return null;
  const resource = (body as { resource?: unknown }).resource;
  if (typeof resource !== "string") return null;
  try {
    const url = new URL(resource);
    return url.protocol === "https:" || url.protocol === "http:" ? resource : null;
  } catch {
    return null;
  }
}
