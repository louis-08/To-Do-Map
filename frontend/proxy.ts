import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { PUBLIC_ROUTES } from "./lib/public-routes";

const isPublic = createRouteMatcher(PUBLIC_ROUTES);

export const proxy = clerkMiddleware(async (auth, req) => {
  if (!isPublic(req)) {
    await auth.protect();
  }
});

// The MCP endpoint and the OAuth discovery documents are excluded from the
// proxy completely (not just made public): Clerk's middleware parses every
// `Authorization: Bearer ...` header as a session token and throws (HTTP 500)
// on tokens it does not understand, e.g. an expired token of an MCP client.
// The backend validates those tokens itself and answers 401 + WWW-Authenticate.
export const config = {
  matcher: [
    "/((?!_next|api/mcp(?:/|$)|\\.well-known/oauth-|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
    "/(api|trpc)/((?!mcp(?:/|$)).*)",
  ],
};
