import { describe, expect, it } from "vitest";
import { backendOrigin, defaultMcpUrl, metadataUrl, resourceFromMetadata } from "./mcp";

describe("backendOrigin", () => {
  it("uses the page origin when no API URL is configured", () => {
    expect(backendOrigin(undefined, "https://todo.example.com")).toBe("https://todo.example.com");
    expect(backendOrigin("", "https://todo.example.com/")).toBe("https://todo.example.com");
  });

  it("uses the origin of an absolute API URL (local dev)", () => {
    expect(backendOrigin("http://localhost:8000/api", "http://localhost:3000")).toBe("http://localhost:8000");
  });

  it("treats a relative API URL as same origin", () => {
    expect(backendOrigin("/api", "https://todo.example.com")).toBe("https://todo.example.com");
  });
});

describe("urls", () => {
  it("builds the endpoint and metadata URLs", () => {
    expect(defaultMcpUrl("https://x.dev")).toBe("https://x.dev/api/mcp");
    expect(metadataUrl("https://x.dev")).toBe("https://x.dev/.well-known/oauth-protected-resource/api/mcp");
  });
});

describe("resourceFromMetadata", () => {
  it("returns the resource of valid metadata", () => {
    expect(resourceFromMetadata({ resource: "https://x.dev/api/mcp", authorization_servers: [] })).toBe(
      "https://x.dev/api/mcp",
    );
  });

  it("rejects anything else", () => {
    expect(resourceFromMetadata(null)).toBeNull();
    expect(resourceFromMetadata("<html>")).toBeNull();
    expect(resourceFromMetadata({})).toBeNull();
    expect(resourceFromMetadata({ resource: 42 })).toBeNull();
    expect(resourceFromMetadata({ resource: "not a url" })).toBeNull();
    expect(resourceFromMetadata({ resource: "javascript:alert(1)" })).toBeNull();
  });
});
