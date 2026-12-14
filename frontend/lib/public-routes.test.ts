import { describe, expect, it } from "vitest";
import { createRouteMatcher } from "@clerk/nextjs/server";
import { PUBLIC_ROUTES } from "./public-routes";

const isPublic = createRouteMatcher(PUBLIC_ROUTES);
const at = (path: string) => ({ nextUrl: new URL(path, "https://todo.example.com") }) as never;

describe("public routes of the Clerk proxy", () => {
  it.each([
    "/sign-in",
    "/sign-up/verify",
    "/manifest.webmanifest",
    "/api/mcp",
    "/api/mcp/",
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-protected-resource/api/mcp",
    "/.well-known/oauth-authorization-server",
    "/.well-known/oauth-authorization-server/api/mcp",
  ])("%s is public", (path) => {
    expect(isPublic(at(path))).toBe(true);
  });

  it.each([
    "/",
    "/settings",
    "/calendar/2026-12",
    "/api/tasks",
    "/api/account",
    "/api/export/markdown",
    "/api/mcpx",
    "/.well-known/oauth-protected-resourcex",
    "/.well-known/other",
  ])("%s stays protected", (path) => {
    expect(isPublic(at(path))).toBe(false);
  });
});
