"""TodoMap MCP server: lets AI clients (Claude, ChatGPT, ...) read and edit a
user's tasks over the Model Context Protocol.

Modules:
    auth   -- Clerk OAuth access-token verification (JWT and opaque tokens).
    tools  -- the MCP tools; thin adapters over the REST routers.
    http   -- the serverless-safe Streamable HTTP endpoint (/api/mcp) and the
              OAuth discovery documents under /.well-known/.
"""
