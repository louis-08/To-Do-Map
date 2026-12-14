# Maintenance Notes

This project is To-Do Map, a calendar-based personal task manager PWA.

## Providers

- App hosting: Vercel Services, with the frontend and FastAPI backend in one project.
- Database: Supabase.
- Authentication: Clerk.
- AI integration: MCP server inside the FastAPI backend at `/api/mcp` (see "MCP Server" below). Clerk is its OAuth authorization server.
- Notifications and reminders are not part of the deployed app.

## Project Structure

```text
/
+-- frontend/   Next.js app
+-- backend/    FastAPI API service
+-- db/         Supabase schema and historical migrations
`-- vercel.json Vercel Services routing
```

## Frontend

The frontend is a Next.js app using React, TypeScript, Tailwind, Clerk, TanStack Query, and dnd-kit.

Important files:

- `frontend/app/` contains the Next.js routes and app layout.
- `frontend/app/calendar/[month]/page.tsx` is the main calendar page and data-fetching layer.
- `frontend/components/` contains reusable UI pieces for the calendar, tasks, settings, and navigation.
- `frontend/lib/api.ts` is the typed API client. It defaults to the same-origin `/api` path.
- `frontend/lib/dates.ts` contains date utilities.
- `frontend/lib/i18n.tsx` contains app text and locale strings.
- `frontend/lib/board.ts` is the pure week-board logic: project lanes, droppable ids, drag-and-drop reordering. Unit tested in `frontend/lib/board.test.ts` (vitest).
- `frontend/lib/projects.tsx` provides projects and project actions to all components via React context.
- `frontend/proxy.ts` protects routes with Clerk. This is named `proxy.ts` for Next.js 16; do not rename it to `middleware.ts`.

Common commands:

```bash
cd frontend
npm run dev
npm run build
npm run start
```

Frontend environment variables:

- `NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY`
- `CLERK_SECRET_KEY`
- `NEXT_PUBLIC_API_URL` only when overriding `/api` for local development, for example `http://localhost:8000/api`.

## Backend

The backend is a FastAPI service routed through Vercel at `/api`.

Important files:

- `backend/main.py` creates the FastAPI app, configures CORS, and registers all routers below `/api`.
- `backend/auth.py` verifies Clerk JWTs using Clerk JWKS.
- `backend/database.py` creates the Supabase client using the service role key.
- `backend/models.py` contains Pydantic request models.
- `backend/routers/tasks.py` handles task CRUD, reorder, and soft delete.
- `backend/routers/rollover.py` moves unfinished day tasks from past dates to today.
- `backend/routers/trash.py` handles restore and permanent delete for deleted tasks.
- `backend/routers/export.py` exports a Markdown backup.
- `backend/routers/settings.py` stores per-user settings.
- `backend/routers/projects.py` handles project CRUD, ordering and soft delete.
- `backend/mcp_server/` is the MCP server for AI clients (see "MCP Server").
- `backend/recurrence.py` is the pure schedule arithmetic for recurring tasks (unit tested in `backend/tests/test_recurrence.py`).

Common commands:

```bash
cd backend
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m uvicorn main:app --reload
```

Backend environment variables:

- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `CLERK_JWKS_URL`
- `ALLOWED_ORIGINS` for local cross-origin development, normally `http://localhost:3000`.
- MCP (all optional): `MCP_PUBLIC_URL`, `CLERK_SECRET_KEY`, `MCP_REQUIRE_AUDIENCE`, `MCP_SCOPES`, `CLERK_API_URL`. See "MCP Server".

## Database

Supabase stores the app data.

Important files:

- `db/schema.sql` contains the base schema.
- `db/migration_deadline.sql` adds `tasks.deadline` and `deleted_tasks.deadline` (both nullable `DATE`). It is idempotent. Run it in the Supabase SQL editor **before** deploying the backend that uses it; the API inserts a `deadline` key on every task create and delete, so those calls fail while the column is missing.
- `db/migration_priority.sql` adds `priority` ('none' | 'medium' | 'high') to `tasks` and `deleted_tasks`, converting existing colours once (red → high, amber → medium). The `color` column is kept but no longer used by the UI.
- `db/migration_description.sql` adds `description` (`TEXT NOT NULL DEFAULT ''`, max 10 000 characters) to `tasks` and `deleted_tasks`. Idempotent. Run it **before** deploying: the API writes `description` on every task create and delete.
- `db/migration_repeat.sql` adds recurring tasks: `repeat_freq`, `repeat_interval`, `repeat_anchor`, `repeat_until`, `repeat_from_id` on `tasks` and `deleted_tasks` (+ CHECK constraints and an index). Idempotent. Run it **before** deploying: the API writes the `repeat_*` columns on every task create and delete.
- `db/migration_projects.sql` adds projects. Run it before deploying the projects feature.
- `db/migration_reminders.sql` is historical and may remain applied. The reminder columns and `push_subscriptions` table are unused by the application and can be cleaned up later with a separate migration.

Main tables:

- `tasks`: user tasks, dates, ordering, completion, priority (none / medium = yellow / high = red), scopes, an optional `deadline` date, an optional `project_id` and a free-text `description` (`''` = none). The legacy `color` column is unused.
- `weekly_objectives`: one weekly objective per user and week.
- `deleted_tasks`: soft-deleted tasks shown in trash. The backend keeps only the latest 30 per user.
- `rollover_log`: tracks whether rollover already ran for a user on a given day.
- `settings`: per-user settings such as auto rollover.
- `projects`: per-user projects (name, color, order). Deleting a project is a soft delete (`deleted_at`): it leaves pickers and settings, but tasks keep their `project_id`, label and lane.

## Projects

- Every task has an optional `project_id` (`NULL` = "Kein Projekt").
- Week view, normal mode: each task shows a project label.
- Week view, project mode (lanes button in the top bar, stored in `localStorage`): every week is split into horizontal lanes, one per active project, plus deleted projects that still have tasks that week, plus "Kein Projekt". Dragging a task into another lane re-assigns its project; `+` in a lane creates the task in that project.
- Task order (`position`) is kept per day column across all projects, so both modes show the same relative order.
- API semantics: in `PATCH /api/tasks/{id}` and `PATCH /api/tasks/reorder`, an omitted `project_id` means unchanged and an explicit `null` clears it (same for `deadline` on `PATCH /api/tasks/{id}`). All other task fields keep the legacy rule "null = unchanged".

## Task description

- Every task has an optional free-text `description` (max 10 000 characters, `''` = none; whitespace-only is stored as `''`).
- Edit it in the task menu ("Beschreibung"): the editor saves when it is left (back, X, click outside, Ctrl/Cmd+Enter or the Save button). Escape discards the edit. "Beschreibung entfernen" clears it.
- A task with a description shows a small note icon right after its text. Clicking the icon opens the editor; hovering shows the start of the text as tooltip.
- API: `description` is accepted on `POST /api/tasks` and `PATCH /api/tasks/{id}`. In PATCH, `""` clears it and `null`/omitted means unchanged (legacy rule). It survives trash and restore and appears in the Markdown export as an indented quote below the task.

## Recurring tasks

- A day task can repeat like a calendar event: every N days / weeks / months / years, optionally until a date. Task menu → "Wiederholen"; a repeating task shows a small repeat icon. Month/quarter/year plans and weekly objectives cannot repeat (API: 422).
- Mechanics: occurrences are **not** all pre-created. Completing a repeating task (`PATCH /api/tasks/{id}` with `done: true`) creates the next one (same text, priority, project, description, rule; deadline keeps its lead time) and returns it as `spawned`. Un-completing deletes that successor again if it is still open. `repeat_from_id` makes this idempotent, so toggling never duplicates.
- The schedule is computed from `repeat_anchor` (the task date when the rule was set), never from the previous occurrence: a monthly rule on the 31st gives 31 Jan, 28 Feb, 31 Mar; rollover or dragging a task does not shift the series. The next occurrence is the first one after both the completed task's date and today, so a late completion skips missed days.
- Changing freq/interval re-anchors on the task's current date; changing only the end date keeps the anchor. `PATCH` semantics: `repeat_freq: null` switches repetition off, `repeat_until: null` removes the end date, omitted = unchanged.
- Deleting an open occurrence ends the series (nothing is created without a completion). To skip one occurrence, complete it.
- Trash keeps the rule; Markdown export adds `(Repeats: every 2 weeks, until 2027-01-01)`.
- "today" in the spawn logic is the server date (UTC), same as rollover.

## MCP Server

AI clients (Claude, ChatGPT, any MCP client) connect to `https://<backend-domain>/api/mcp` (production: `https://to-do-map-backend.vercel.app/api/mcp`, the URL the Settings card shows) and act on the signed-in user's tasks. Settings → "AI integration (MCP)" shows the URL, a live status and setup steps (`frontend/components/McpServerInfo.tsx`, `frontend/lib/mcp.ts`).

### Architecture

```text
MCP client ──POST /api/mcp (Bearer token)──► Vercel (backend project) ──► FastAPI
   │                                                     ├─ mcp_server/http.py   auth + one stateless MCP request
   │                                                     ├─ mcp_server/tools.py  tools → existing routers (single source of truth)
   │                                                     └─ mcp_server/auth.py   Clerk token verification
   └─ OAuth 2.1 (DCR, PKCE, consent) ──► Clerk (authorization server)
```

- **Serverless-safe.** Every request builds its own stateless `StreamableHTTPSessionManager` (JSON responses, no `Mcp-Session-Id`, no SSE). Nothing depends on the ASGI lifespan or on state in memory, so cold starts and multiple instances behave identically. Verified with `uvicorn --lifespan off`.
- `GET` and `DELETE /api/mcp` answer `405` (allowed by the MCP spec). A `GET` would otherwise open an SSE stream that never ends and pin the function until its timeout.
- Protocol versions: handshake era (2024-11-05 … 2025-11-25, `initialize`) and the stateless 2026-07-28 protocol. SDK: `mcp==2.3.0` (pinned; `http.py` uses `MCPServer._lowlevel_server`, re-check on upgrade).
- Errors of the routers (`HTTPException`) become MCP tool errors (`isError: true`) with the router's message.

### Auth flow

1. Client calls `/api/mcp` without token → `401` with `WWW-Authenticate: Bearer resource_metadata="https://<backend-domain>/.well-known/oauth-protected-resource/api/mcp", scope="profile email"`.
2. Client reads that document (RFC 9728): `authorization_servers = [<Clerk issuer>]`.
3. Client reads Clerk's authorization-server metadata, registers itself (dynamic client registration), runs authorization code + PKCE, the user signs in and consents.
4. Client calls `/api/mcp` with the access token. `mcp_server/auth.py` accepts:
   - **JWT access tokens** (`typ: at+jwt`), verified with the same JWKS as the web app, issuer pinned. Web-app *session* tokens (`typ: JWT`) are rejected.
   - **Opaque access tokens**, verified via Clerk Backend API `POST /oauth_applications/access_tokens/verify` (needs `CLERK_SECRET_KEY`), cached 60 s per instance.
   - **Audience**: an `aud` claim must equal the public resource URL (`https://<backend-domain>/api/mcp`). Tokens without `aud` are accepted unless `MCP_REQUIRE_AUDIENCE=true`.
5. The token's `sub` (Clerk user id) is the `user_id` for every tool.

`scopes_supported` is `profile email` on purpose (found while debugging the first MCP version in June 2026): Clerk rejected `openid` for dynamically registered clients, and an empty list makes clients fall back to Clerk's list (which contains `openid`) → `invalid_scope`.

**Clerk proxy exclusion (only matters on the frontend domain).** The MCP URL points at the backend project, which Clerk's proxy never sees. Should MCP ever be served through the frontend domain (`www.to-do-map.date`), note that `frontend/proxy.ts` runs in front of every request there, including `/api/*`. Without a session cookie `auth.protect()` answers `/api/*` with a 404, and the middleware also parses any `Authorization: Bearer` header itself and fails with HTTP 500 on tokens it does not understand. MCP clients send no cookie, only an OAuth token. Therefore `/api/mcp` and `/.well-known/oauth-*` are excluded in `config.matcher` of `proxy.ts` (the backend validates the token and answers 401 itself). If you change the matcher, re-check with `curl -i -X POST https://<frontend-domain>/api/mcp` after adding the rewrite: the answer must be a JSON `401` with `www-authenticate`, never an HTML 404/500. `lib/public-routes.ts` is a second line of defence.

`/.well-known/oauth-authorization-server` relays Clerk's metadata (cached 1 h) for older clients that look for it on the MCP origin. **Which domain?** The web app talks to the backend project directly (`NEXT_PUBLIC_API_URL` = `https://to-do-map-backend.vercel.app/api`, seen in the runtime logs). The custom domain `www.to-do-map.date` does **not** forward `/api/*` or `/.well-known/*` to the backend (verified 2026-12-14: Next.js answers 404, the rewrites of the root `vercel.json` have no effect there). The MCP URL is therefore the backend project's domain. To serve MCP under the custom domain you would add rewrites for `/api/mcp` and `/.well-known/oauth-*` to the frontend project (`next.config.ts`) and set `MCP_PUBLIC_URL` on the backend.

### Tools

| Tool | Kind | Notes |
| --- | --- | --- |
| `get_overview` | read | Today, this week, week objectives, overdue, deadlines (14 days), month/quarter/year plans, projects. Optional `today` = user's local date. |
| `list_tasks` | read | Date range (max 800 days), filters `level`, `status`, `project`. |
| `search_tasks` | read | Case-insensitive in text and description (`ILIKE`, `%`/`_` escaped). |
| `list_projects`, `list_trash`, `export_markdown` | read | |
| `create_task` | write | `level` = day / week / month / quarter / year; date anchored automatically (Monday, 1st, quarter start, 1 Jan); appended at the end of its cell; project by id or exact name; priority, deadline, description, repetition. |
| `update_task` | write | Omitted = unchanged; `clear=[project, deadline, description, repeat, repeat_until]` removes values. Moving date/level appends at the end of the target cell. A repeating task must clear `repeat` before leaving the day level. |
| `complete_task` | write | Completing a repeating task returns `next_occurrence`; reopening removes it again. |
| `delete_task` / `restore_task` | write | Trash, same as the web app. |
| `run_rollover` | write | Same as `POST /api/rollover`. |
| `create_project`, `update_project`, `delete_project` | write | Colors: grey, red, amber, green, blue, purple. |

Not exposed on purpose: account deletion, permanent trash deletion, the legacy `weekly_objectives` table (the UI shows week objectives as tasks with `is_weekly_objective`).

### Setup (once)

1. Clerk Dashboard → **OAuth applications → Settings**: enable **Dynamic client registration**. Keep the consent screen on.
2. Clerk access-token format: **JWT** is recommended (verified locally, no extra secret). For opaque tokens set `CLERK_SECRET_KEY` on the backend service.
3. Optional hardening: enable **Include audience** in Clerk, deploy, then set `MCP_REQUIRE_AUDIENCE=true`.
4. Optional: `MCP_PUBLIC_URL=https://<backend-domain>` on the backend if the URL derived from `X-Forwarded-Host` is not the public one (e.g. several domains).
5. Verify: `curl -i -X POST https://<backend-domain>/api/mcp` → `401` with `resource_metadata`; `curl https://<backend-domain>/.well-known/oauth-authorization-server` must contain a `registration_endpoint` (otherwise dynamic client registration is still off in Clerk); then add the connector in Claude.

### Local test

Start the backend (uvicorn, see "Backend"), then:

```bash
npx @modelcontextprotocol/inspector   # transport Streamable HTTP, URL http://localhost:8000/api/mcp
```

The inspector runs the OAuth flow against the Clerk dev instance from `CLERK_JWKS_URL`.

## Tests

Backend (pytest, in-memory fake of the Supabase client, no credentials needed). The MCP tests (`tests/test_mcp_*.py`) cover token verification (JWT + opaque), the HTTP/OAuth discovery surface, every tool, and full round trips with the official MCP client over ASGI in both protocol generations:

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest
```

Frontend (vitest):

```bash
cd frontend
npm test
```

## Deployment Checklist

0. Apply any new file in `db/` (currently `migration_deadline.sql`, `migration_projects.sql`, `migration_priority.sql`, `migration_description.sql` and `migration_repeat.sql`) to Supabase first.
1. In Vercel project settings, select the Services framework.
2. Build the frontend with `npm.cmd run build` from `frontend`.
3. Set Clerk variables for the frontend and Supabase, Clerk JWKS, and CORS variables for the backend service.
4. Do not set `NEXT_PUBLIC_API_URL` in Vercel unless a non-default API path is intentionally required.
5. Deploy without a `crons` configuration.
6. Verify `/api/health`, sign-in, task CRUD, trash restore/delete, rollover, export, settings, and account deletion.
7. MCP: Clerk dynamic client registration enabled (see "MCP Server → Setup"), `POST https://<backend-domain>/api/mcp` without token returns `401`, `/.well-known/oauth-authorization-server` has a `registration_endpoint`, Settings shows "MCP server online".
